# Fix H3 (synopsis-only approval applies relations) & H4 (mid-journal cancel orphans proposals)

## Context

Two audit findings against the review/sync pipeline:

**H3 — `approved_synopsis_only` still writes relations to Kanka.**
The status route (`kanka_wiki_updater/review/web/__init__.py:321`) treats
`'approved_all'` and `'approved_synopsis_only'` identically and calls
`sync_engine.apply_proposal()` (line 325) with no way to suppress relations.
The UI (`review/web/static/js/app.js:1304`, `approveSynopsisOnly()`) sends
`status: 'approved_synopsis_only'` without stripping `relation_changes`, and
`apply_proposal` (`sync/sync_engine.py:253`) processes `relation_changes`
unconditionally in its section 2 (line ~416: `rel_changes = proposal.get('relation_changes', [])` … loop).
AGENTS.md advertises "synopsis-only approval" as a feature; as wired, that
approval applies relations too.

**H4 — Mid-journal cancellation leaves orphaned proposals; the next run duplicates them.**
In `sync/ingest_journal.py` `run_ingest()`, cancellation is checked after each
entity's LLM call (~line 445): it sets `cancelled_during_journal = True` and
breaks. The journal is then **not** marked processed (`ingest_journal.py:466`:
`if not cancelled_during_journal: state.mark_journal_processed(...)`), which is
correct — but proposals already appended via `state.append_to_queue` for the
entities processed so far **remain in the queue** (`core/state.py:160`
`append_to_queue` is a plain `extend`, no dedup). Re-running sync reprocesses
that journal (not in `processed_journals`) and queues a **second** set of
update/new-entity proposals for the same entity+journal pairs.

The same orphan pattern exists in the retry-journal thread
(`review/web/__init__.py` `_retry_thread`, entity loop breaks on
`_sync_cancelled.is_set()` around line 1163) — partial proposals stay queued
while nothing marks the journal processed.

## Approach

### H3 — engine-level `apply_relations` parameter

- `sync/sync_engine.py` — `apply_proposal(client, proposal, entity_index_cache, apply_relations=True)`:
  - Gate section 2 (relation changes) on `apply_relations`. When
    `apply_relations=False` and the proposal has `relation_changes`, append a
    detail line like `"Skipped N relation change(s) — synopsis-only approval"`
    so the apply result/message reflects it (visible in UI toast + revert log).
  - Section 1 (synopsis update / new-entity creation) is unchanged — synopsis-only
    still syncs the synopsis and still creates new entities (existing behavior).
  - Default `True` keeps every existing caller's behavior.
- `review/web/__init__.py` `update_status` route (line 325): pass
  `apply_relations=(status_value == 'approved_all')`.
- `sync_proposal` route (line 445) keeps the default (full apply).
- Capability stays in the engine, not the caller — no client-side stripping.

### H4 — delete the cancelled journal's pending proposals on cancel

Confirmed approach (user decision): **delete-on-cancel** rather than
dedup-on-append, because:

- Deterministic end state: journal unprocessed + zero of its proposals → next
  run regenerates cleanly, no stale/partial mixing.
- Dedup-on-append has a real failure mode: a cancelled run may have queued an
  LLM-error stub (`_llm_error`) for entity X; on the re-run, a *good* proposal
  for X would be deduped away by `(proposal_type, entity_id, source_journal)`,
  leaving the stub. It would also block intentional re-queueing.
- No change to `append_to_queue`'s global semantics (other callers: retry
  thread, error stubs — all unaffected).

Implementation:

- `core/state.py` — new helper, e.g.
  `delete_pending_journal_proposals(journal_id, journal_title=None)` built on
  the existing `update_queue(modifier)` transaction wrapper: drop queue entries
  where `_journal_id == journal_id` **and** `status == 'pending'` (never touch
  applied/rejected entries — revert linkage). Fallback match on
  `source_journal == journal_title` for entries lacking `_journal_id`.
- `sync/ingest_journal.py` — in the mid-journal cancel branch (where
  `cancelled_during_journal = True` is set), call the new helper for the current
  journal before breaking. Journal stays unprocessed; next run regenerates it.
- `review/web/__init__.py` `_retry_thread` — on the `_sync_cancelled` break in
  the entity loop, call the same helper for the retried journal so a cancelled
  retry doesn't orphan its partial proposals either.
- Emit an SSE note (existing `status_change`/buffer mechanism) so the UI knows
  the cancelled journal's proposals were rolled back — optional polish.

## Files to modify

- `kanka_wiki_updater/sync/sync_engine.py` — `apply_proposal` signature + relation-phase gate.
- `kanka_wiki_updater/review/web/__init__.py` — status route passes `apply_relations`; retry thread cancel cleanup.
- `kanka_wiki_updater/core/state.py` — new `delete_pending_journal_proposals()` helper.
- `kanka_wiki_updater/sync/ingest_journal.py` — cancel-branch cleanup call.
- Tests (below).

## Reuse

- `core/state.py` `update_queue(modifier)` — existing transactional read-modify-write
  with lock retry; the new helper is just another modifier (same pattern as
  `append_to_queue` at `core/state.py:160`).
- `queue_manager` already deletes a journal's proposals in the
  `revert --journal` flow (`cli/revert.py`) — same matching semantics
  (`_journal_id`, fallback title) to stay consistent.
- Existing synopsis-only guard tests (`tests/test_review/test_review_web.py`
  `test_approve_synopsis_only_triggers_sync` ~line 830,
  `test_approve_synopsis_only_on_llm_error_stub_returns_409` ~line 165) only
  assert `update_entity_entry` was called — they stay green; new tests assert
  the negative.

## Steps

- [x] 1. `sync_engine.apply_proposal`: add `apply_relations: bool = True` param; gate section 2; add skip-detail line when relations are skipped but present.
- [x] 2. `review/web/__init__.py` `update_status`: pass `apply_relations=(status_value == 'approved_all')`.
- [x] 3. `core/state.py`: add `delete_pending_journal_proposals(journal_id, journal_title=None)` via `update_queue`.
- [x] 4. `ingest_journal.py`: call the helper in the mid-journal cancel branch.
- [x] 5. `review/web/__init__.py` `_retry_thread`: same cleanup on its cancel break.
- [x] 6. Tests:
  - H3: synopsis-only on an update proposal with `relation_changes` → `update_entity_entry` called, `create_relation`/`delete_relation` **not** called, result message notes skipped relations; `approved_all` still applies relations.
  - H4: `run_ingest` with `cancelled_event` set mid-journal → queue contains none of that journal's proposals, journal not in processed ids; re-run (with cancel cleared) queues exactly one set.
  - H4 retry: cancelled retry thread leaves no pending proposals for the journal.
- [x] 7. `ruff check .` + `ruff format .` + full `pytest`.
- [x] 8. `detect_changes()` (GitNexus) before committing.

## Verification

- `pytest tests/test_review/test_review_web.py tests/test_sync/ -v`
- `pytest` (full suite), `ruff check .`
- Manual: run web UI, sync a journal, cancel mid-run → Sync tab queue loses the
  partial journal's proposals; re-sync → one clean set. Approve a proposal with
  relations via "Synopsis only" → Kanka synopsis updated, relations untouched.
