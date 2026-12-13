# H5: Extract `_process_journal` from `run_ingest` and dedupe the retry-journal path

## Context

`run_ingest` (`kanka_wiki_updater/sync/ingest_journal.py:248-499`) is a ~250-line
function mixing fetching, filtering, sorting, per-journal LLM orchestration, queue
writes, callback emission, cancellation handling, progress printing, and cursor
management (nesting up to 5 levels).

`review/web/__init__.py` `_retry_thread` (`kanka_wiki_updater/review/web/__init__.py:1116-1225`)
re-implements the per-entity loop and the entire `error_proposal` dict literal
(`review/web/__init__.py:1189-1207` ≈ `ingest_journal.py:402-423`) instead of
reusing the engine. The duplication has already drifted into a bug:

- **Bug:** the retry thread does `known_names = set(index.keys())`
  (`review/web/__init__.py:1130`), but `build_entity_index` is keyed by **entity
  IDs (ints)** (`sync/synopsis_generator.py:122-125`). So `propose_new_entities` /
  `_is_known_entity` receive numeric IDs as "known names" and new-entity dedup is
  silently disabled on the retry path. The correct form is
  `known_names = set(name_to_id.keys())` (cf. `ingest_journal.py:309`).

**Outcome:** one per-journal processing routine shared by `run_ingest` and the
retry endpoint; the dedup bug fixed; the duplicated loop and the private
`_build_journal_url` import deleted from the web layer.

## Approach

1. **Extract `_process_journal(journal, index, known_names, cbs, tracker, cancelled_event=None)`**
   from the body of the `run_ingest` journal loop (`ingest_journal.py:317-497`).
   It owns everything that is per-journal:

   - `find_mentioned_entities` + `propose_new_entities`
   - `journal_entities_discovered` callback (new-entity names first, then mentions)
   - queuing new-entity candidates (`state.append_to_queue`, `known_names.add`,
     `new_entity_suggestion` callback)
   - the per-entity loop: `entity_started` → `propose_update` → queue or
     `error_proposal` fallback → `llm_result` → post-entity cancellation check
     with partial-proposal rollback (`state.delete_pending_journal_proposals`)
   - new-candidate `llm_result` callbacks (skipped when cancelled mid-journal)
   - `journal_completed` callback (fires even when cancelled — current behavior)

   It returns a plain dict of counts so `run_ingest` can accumulate exactly as
   today:

   ```python
   {
       'updates_queued': int,      # journal_entity_count (update + error proposals)
       'new_entities': int,        # len(new_candidates)
       'has_units': bool,          # total_units > 0 (gates entities_processed accumulation)
       'cancelled': bool,          # cancelled_during_journal
   }
   ```

   Cancellation semantics stay exactly as in `run_ingest` today: check the event
   after each entity's `llm_result` (in-flight LLM call completes, then rollback +
   break). The retry thread currently checks *before* each entity instead;
   adopting `run_ingest`'s semantics is strictly better (an in-flight entity's
   proposal is queued and rolled back consistently) and the existing retry
   rollback test still passes under it (verified against
   `tests/test_sync/test_cancel_proposal_rollback.py:146-220`: cancel lands
   during entity 42's LLM call → `cancel_seen == [42]`, rollback for journal 7,
   queue empty).

2. **Slim `run_ingest` down** to: index build → fetch/filter/sort → loop calling
   `_process_journal` → accumulate totals → `mark_journal_processed` (only when
   `not result['cancelled']`, with the `(i/N) ... mm:ss` timing print kept here)
   → cursor finalize (`set_last_sync`) → `sync_completed` → summary. Marking
   processed stays in `run_ingest` (not in `_process_journal`) because the retry
   path must **not** mark journals processed — preserving current retry behavior.

3. **Rewrite `_retry_thread`** (`review/web/__init__.py:1116-1225`) to:
   - build the index, compute `name_to_id = {data['name']: eid ...}` and
     `known_names = set(name_to_id.keys())` — **the bug fix**;
   - locate the journal by name (no `since` filter — keep the existing comment);
   - call `_process_journal(journal_data, index, known_names, callbacks, tracker,
     cancelled_event=_sync_cancelled)`;
   - `emitter.status_change('completed')` only when `not result['cancelled']`;
   - keep the existing try/except → `emitter.status_change('error')` wrapper.
   - Delete the duplicated entity loop, the duplicated `error_proposal` literal,
     and the `_build_journal_url` import (`review/web/__init__.py:1119-1127`).

   The route-level callbacks (`on_entity_started`, `on_llm_result`, etc.,
   `review/web/__init__.py:1029-1114`) stay as-is — they're the web layer's
   progress/recording contract, not duplication of engine logic.

## Files to modify

- `kanka_wiki_updater/sync/ingest_journal.py` — add `_process_journal`, slim
  `run_ingest`.
- `kanka_wiki_updater/review/web/__init__.py` — rewrite `_retry_thread` body.
- `tests/test_sync/test_ingest_callbacks.py` (or a new
  `tests/test_sync/test_process_journal.py`) — regression test for the
  `known_names` bug.

## Reuse

- `find_mentioned_entities`, `propose_new_entities`, `propose_update`,
  `build_entity_index`, `_build_journal_url`, `_is_known_entity` — all already
  module-level in `ingest_journal.py`; `_process_journal` calls them via module
  globals so existing `umock.patch.object(ij, ...)` tests keep working.
- `state.append_to_queue`, `state.delete_pending_journal_proposals`,
  `state.mark_journal_processed` — unchanged.
- `RelationTypeTracker` — one instance built per run, passed into
  `_process_journal` (same as today).

## Steps

- [x] 1. Add `_process_journal(journal, index, known_names, cbs, tracker, cancelled_event=None)`
      in `ingest_journal.py` containing the extracted loop body (steps above);
      keep the error_proposal literal as the single copy.
- [x] 2. Rewrite `run_ingest`'s Phase 2 loop to call `_process_journal` and
      accumulate the returned counts; keep cancellation-at-journal-boundary check,
      timing print, `mark_journal_processed`, cursor finalize, and summary shape
      (`total_proposals`, `total_new_entities`, `journals_processed`,
      `entities_processed`) byte-identical.
- [x] 3. Rewrite `_retry_thread` in `review/web/__init__.py` to call
      `_process_journal` with `known_names = set(name_to_id.keys())`; delete the
      duplicated loop, `error_proposal` literal, and `_build_journal_url` import.
- [x] 4. Add regression test: drive `/api/sync/retry-journal` with patched
      `ij.propose_new_entities` capturing `known_names`; assert it contains
      entity **names** (strings) and no int IDs. (Mirrors the patching style of
      `test_retry_thread_cancel_rolls_back_partial_proposals`.)
- [x] 5. `ruff check . && ruff format .` then `pytest`.

## Verification

- `pytest tests/test_sync/ tests/test_review/` — especially:
  - `test_cancel_proposal_rollback.py::test_retry_thread_cancel_rolls_back_partial_proposals`
  - `test_ingest_callbacks.py::TestCancel*` (pre-set cancel → 0 journals; mid-flight
    cancel → `journals_processed == 1`)
  - `test_sync_orchestrator.py` (black-box on `run_ingest`)
- `ruff check .` clean.
- Manual smoke (optional, needs `.env`): start web UI → Sync tab → retry a
  journal → confirm per-entity progress events still stream and new-entity
  suggestions are deduped against existing entity names.
