# Plan: Review-web hardening — R-N3 (SSE callback factory) & R-N4 (split god module)

Status: READY
Follow-up to `2026-12-14-review-hardening-rn1-rn2.md` (archived).

## Context

Code review surfaced two structural defects in `kanka_wiki_updater/review/web/__init__.py`
(1184 LOC):

### R-N3 — Duplicated, already-drifted SSE callback wiring

`run_sync` (`:655-752`) and `retry_journal` (`:929-1006`) each hand-build the full
8-callback ingest dict inline. The copies have **already drifted**:

| Callback | `run_sync` | `retry_journal` |
|---|---|---|
| `journal_completed` | marks leftover pending/processing entities done **and emits an `entity_progress` frame with `status='journal_complete'`** (`:735-741`) | marks leftovers done but **never emits `journal_complete`** |
| `journal_entities_discovered` | marks each entity `pending` + emits progress frame | **no-op lambda** |
| `proposal_queued` | reads `proposal.get('source_journal', '')` | uses outer-scope `journal_name` (equivalent today — `_process_journal` sets `source_journal`, `sync/ingest_journal.py:296` — but inconsistent wiring) |

Both routes also duplicate the job-launch boilerplate: single-active-sync guard,
`_prune_sync_buffers()`, `run_id` generation, `create_job` + `_SSECallbackEmitter`,
buffer-attach-before-start, `contextlib.suppress(ValueError)` around `start_job`.

Neither route uses `sync_events.merge_callbacks()` (`sync/sync_events.py:83-105`) —
the validated-contract helper that exists precisely to catch silent key typos.

Note: `journal_complete` is not in `ENTITY_STATUSES` (`sync_events.py:111`) and
`app.js` currently drops those frames (its `entity_progress` handlers require
`data.name`; journal_complete payloads carry only `journal_name`) — so today's
drift is not user-visible. **Decision: Python-only**; frontend consumption of
`journal_complete` is explicitly out of scope (follow-up if ever wanted).

### R-N4 — `review/web/__init__.py` god module

One 1184-LOC module holds: Flask app factory + 17 routes, the SSE stream generator
(`:770-865`), the shared entity-index cache (`:63-113`), revert conflict detection
(`_revert_identity` `:116-127` + first-touch-recency computation inside the
`revert_journals` route `:344-405`), the retry-journal body (journal lookup +
`_process_journal` wiring, `:1010-1050`), and the full regenerate-entity flow
(journal locate → entity resolve → `build_synopsis_proposal` → state recording,
`:1066-1165`). The module's own header claims "thin routes call these for all
business logic" — two routes violate that.

## Decisions (approved)

1. **Split shape**: blueprint split + 2 logic extractions — routes move to
   blueprint modules; SSE/cache/conflicts/callbacks become sibling modules;
   retry body → `ingest_journal.run_single_journal()`; regenerate-entity flow →
   `synopsis_generator` helper. `__init__.py` becomes a thin factory.
2. **Frontend**: Python-only; `app.js` untouched.
3. **Factory scope**: full `_start_ingest_job()` helper absorbing the duplicated
   launch boilerplate, not just the callback dict.

## Approach

Three phases, each independently testable (fix → extract → split):

### Phase 1 — R-N3: one callback factory + one job starter (in current `__init__.py`)

```python
def _make_ingest_callbacks(job_id, run_id) -> IngestCallbacks:
    emitter = _SSECallbackEmitter(job_id)
    ...  # the 8 handlers, written once
    return merge_callbacks({...})   # validated contract — typos raise ValueError

def _start_ingest_job(id_prefix, body):
    # single-active guard (409) → _prune_sync_buffers() → run_id (UTC ISO)
    # → create_job(id_prefix) → attach buffer under _sync_lock BEFORE start
    # → contextlib.suppress(ValueError): start_job
    # returns (job_id, run_id); raises/returns 409 signal for the guard
```

- `run_sync` and `retry_journal` keep only their `_run_body`/`_retry_body` and
  `id_prefix` (`'sync'` vs `'retry'`), then call `_start_ingest_job`.
- Drift fixed by construction: retry now emits `journal_complete` and handles
  `journal_entities_discovered` identically; `proposal_queued` reads
  `source_journal` from the proposal in both paths.
- Handlers close over `job_id`/`run_id` only — no per-route state needed
  (verified: the retry closure's `journal_name` usage is replaceable by
  `proposal['source_journal']`, which `_process_journal` always sets).

### Phase 2 — business-logic extractions (still in current layout)

**`sync/ingest_journal.py::run_single_journal(client, journal_name, callbacks=None, cancelled_event=None)`**
— mirrors `run_ingest` (`:361`) for one journal; absorbs the retry `_retry_body`:
`merge_callbacks` → `build_entity_index` → `name_to_id`/`known_names` →
`RelationTypeTracker().load()` → find journal by name (no `since` filter — the
cursor may have advanced past it; `journal_types=config.SESSION_JOURNAL_TYPES or None`)
→ `RuntimeError(f'Journal not found: {journal_name}')` if absent →
`_process_journal(journal_data, index, known_names, cbs, tracker, cancelled_event=..., label=journal_name)`.
Retries still deliberately do NOT mark the journal processed.

**`sync/synopsis_generator.py::regenerate_skipped_entity(client, *, journal_name=None, journal_id=None, entity_name='')`**
— absorbs the regenerate-entity route flow (`:1066-1165`): locate source journal
(by `journal_id` via `get_journal`, else scan `get_journals` by name), resolve
entity (mentioned-in-journal first via `find_mentioned_entities`, then strict
`entity_match.exact_entity_match` fallback), call
`build_synopsis_proposal(..., force=True)`.
Return contract (route keeps HTTP mapping + state writes, matching the existing
`regenerate_proposal` pattern where the route persists):

```python
{'status': 'queued'|'skipped'|'error', 'error': str|None, 'error_kind': 'upstream'|'not_found'|'llm'|None,
 'journal': str, 'entity': str, 'proposal': dict|None}
```

Route mapping preserved exactly: `upstream` → 502 (`Cannot contact Kanka` /
`Cannot build entity index`), `not_found` → 404, `llm` → 200 `{'ok': False,
'status': 'error', ...}` + `record_entity_result(..., 'error')`; `skipped` →
`record 'skipped'` + 200; `queued` → `record 'done'` + `append_to_queue` + 200.
`synopsis_generator` stays state-free (it imports no `core.state` today — keep it).

### Phase 3 — R-N4: module split (pure move + rewire)

Target layout under `kanka_wiki_updater/review/web/`:

| Module | Contents | ~LOC |
|---|---|---|
| `__init__.py` | `create_app()` (init_db + register 4 blueprints), `main()`, compat re-exports (`EVENT_ENTITY_PROGRESS`, `EVENT_PROPOSAL_PUSHED`, `EVENT_STATUS_CHANGE`, `_SSECallbackEmitter`, `_emit_sse` — `as`-bound like today) | ~110 |
| `deps.py` | `_sync_lock`, `make_client()` — the single `KankaClient` factory; one test patch target replaces the ~12 `review.web.KankaClient` sites | ~25 |
| `entity_index.py` | `ENTITY_INDEX_CACHE_TTL`, `_entity_index_cache`, `_invalidate_entity_index()`, `_shared_entity_index(client)`, `_register_created_entity(proposal, cache)` (`:63-113` verbatim) | ~90 |
| `sse.py` | `_sync_buffers`, `_prune_sync_buffers()`, `_SSE_IDLE_TIMEOUT`, `_emit_sse()`, `_SSECallbackEmitter`, `attach_buffer(job_id)`; stream generator extracted from `sync_output` into `stream_job_frames(job_id)` (route keeps 404/terminal guards + `Response` wiring) | ~180 |
| `sync_jobs.py` | Phase-1 `_make_ingest_callbacks(job_id, run_id)` + `_start_ingest_job(id_prefix, body)` | ~150 |
| `revert_conflicts.py` | `_revert_identity(entry)` + pure `compute_journal_conflicts(groups)` (first-touch-recency from `:344-405`) + `build_journal_summaries()` payload assembly | ~90 |
| `routes_review.py` | blueprint: `/`, `/api/proposals`, `.../status`, `.../edit`, `.../relation`, `.../sync`, `.../regenerate` | ~260 |
| `routes_sync.py` | blueprint: `/api/sync/run`, `/output`, `/cancel`, `/status`, `/retry-journal`, `/entity-results`, `/regenerate-entity` | ~300 |
| `routes_revert.py` | blueprint: `/api/revert/journals` GET, `/api/revert/journal` POST | ~70 |
| `routes_meta.py` | blueprint: `/api/entities`, `/api/known-relation-types` GET/POST, `/api/tree-state` GET/POST | ~90 |

- Blueprints register full `/api/...` rules (no url_prefix) — **URLs unchanged**.
- No single file exceeds ~350 LOC.
- Each new module binds its own `_debug = make_debug('WEB')` (per `core/debug.py`
  convention — flag captured at import).
- Stateful names (`_sync_buffers`, `_entity_index_cache`, `_SSE_IDLE_TIMEOUT`)
  move with their owning module; **re-exports cannot preserve them** (submodules
  read their own globals), so test patch targets update mechanically (below).
- `pyproject.toml`: add `per-file-ignores` F401 entry for the new `__init__.py`
  re-export lines if ruff flags them (same pattern as `sync_engine.py`).

## Test impact (mechanical updates, listed)

| Current | Becomes |
|---|---|
| `mock.patch('kanka_wiki_updater.review.web.KankaClient', ...)` (~12 sites: `tests/test_review/test_review_web.py`, `test_synopsis_only_apply.py`, `test_entity_index_cache.py`) | `mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', ...)` |
| `rw._sync_buffers` (`tests/conftest.py:105,155`; `test_review_web.py:457,519`; `tests/test_sync/test_ingest_callbacks.py:38,546,562,581`; `test_sync_events.py:25`) | `sse._sync_buffers` |
| `monkeypatch.setattr(rw, '_SSE_IDLE_TIMEOUT', ...)` (`test_review_web.py:464,479`) | setattr on `sse` (generator must read the module global at call time — it already does) |
| `rw._entity_index_cache` / `_invalidate_entity_index` / `_shared_entity_index` (`test_entity_index_cache.py:22,53,62-74`; `test_synopsis_only_apply.py:25,62`) | `entity_index` module |
| `from ...review.web import EVENT_*, _SSECallbackEmitter, _emit_sse` (`test_ingest_callbacks.py:540,558,575`; `test_sync_events.py:78`) | unchanged via `__init__.py` re-exports |
| `create_app` (`conftest.py:102`, `test_review_web.py:27,809`) | unchanged |
| Revert endpoint tests (`test_review_web.py:2023-2108`) | unchanged (route behavior identical) |

**New tests:**
- Factory drift guard (extend `tests/test_sync/test_ingest_callbacks.py`): retry
  job's `journal_completed` emits a `journal_complete` frame; retry
  `journal_entities_discovered` marks entities pending; both routes' callback
  dicts pass `merge_callbacks` validation.
- Unit tests for `compute_journal_conflicts` (mirror endpoint tests `:2023-2077`
  at function level: oldest-touch rule, most-recent-journal never conflicts).
- `run_single_journal` smoke test (mocked client; asserts `_process_journal`
  called with resolved index/known_names/tracker; journal-not-found raises).
- `regenerate_skipped_entity` contract tests (mocked client + generator:
  queued/skipped/error statuses, error_kind mapping).

## Files to modify

- `kanka_wiki_updater/review/web/__init__.py` — shrink to factory + re-exports.
- new: `review/web/deps.py`, `entity_index.py`, `sse.py`, `sync_jobs.py`,
  `revert_conflicts.py`, `routes_review.py`, `routes_sync.py`, `routes_revert.py`,
  `routes_meta.py`.
- `kanka_wiki_updater/sync/ingest_journal.py` — add `run_single_journal`.
- `kanka_wiki_updater/sync/synopsis_generator.py` — add `regenerate_skipped_entity`.
- `pyproject.toml` — possible F401 per-file-ignore.
- tests: `tests/conftest.py`, `tests/test_review/test_review_web.py`,
  `test_entity_index_cache.py`, `test_synopsis_only_apply.py`,
  `tests/test_sync/test_ingest_callbacks.py`, `test_sync_events.py` (+ new tests).
- `AGENTS.md` — update the package-layout table row for `review/web/` after the split.
- `docs/plans/` — archive this plan as `docs/plans/archive/` when shipped.

Not touched: `app.js`, `index.html`, `sync_orchestrator.py`, `sync_events.py`
(`journal_complete` stays out of `ENTITY_STATUSES` — it's a journal-level frame,
not an entity status), `cli/revert.py` (conflict logic stays web-side; only the
computation moves to a pure function).

## Reuse

- `sync/sync_events.py`: `merge_callbacks`/`default_callbacks`/`IngestCallbacks`
  (factory validation), `EVENT_*`, `PROPOSAL_*` constants.
- `sync/sync_orchestrator.py`: `create_job(id_prefix=...)`, `start_job`,
  `list_jobs`, `get_job_status`, `set_entity_status`, `get_entity_progress`,
  `cancel_sync` — unchanged.
- `sync/ingest_journal.py`: `_process_journal` (`:187`), `run_ingest` (`:361`),
  `RelationTypeTracker`, `find_mentioned_entities`.
- `sync/synopsis_generator.py`: `build_synopsis_proposal`, `regenerate_proposal`
  (return-result/route-persists pattern to mirror).
- `core/entity_match.py`: `build_entity_index`, `build_name_map`,
  `exact_entity_match`.
- `core/debug.py`: `make_debug('WEB')` per new module.

## Steps

- [x] **Phase 1 (R-N3)**: add `_make_ingest_callbacks(job_id, run_id)` +
      `_start_ingest_job(id_prefix, body)` in `__init__.py`; rewire `run_sync`
      and `retry_journal`; delete both inline callback sets.
- [x] **Phase 1 tests**: retry emits `journal_complete`; discovered-entities
      parity; `merge_callbacks` validation; existing SSE tests green.
- [x] **Phase 2a**: add `run_single_journal` to `ingest_journal.py`; retry
      `_retry_body` becomes a thin call; smoke test.
- [x] **Phase 2b**: add `regenerate_skipped_entity` to `synopsis_generator.py`;
      route keeps HTTP mapping + state writes; contract tests.
- [x] **Phase 3**: create the 9 sibling modules (pure moves); `__init__.py`
      registers blueprints + re-exports; move stateful names; update test patch
      targets per the table; add `compute_journal_conflicts` unit tests.
- [x] `ruff check . --fix` + `ruff format .`; full `pytest`.
- [ ] Update `AGENTS.md` package-layout row; archive this plan.

## Verification

- `pytest` — all suites; web tests drive routes through the Flask test client
  (URLs and JSON schemas unchanged, so route tests must pass without assertion
  changes beyond patch targets).
- `ruff check .` clean; `ruff format` applied.
- Manual smoke: `python -m kanka_wiki_updater.review.web` → start a sync and a
  journal retry; confirm via the browser SSE/devtools (or `curl`) that both
  streams now carry identical event shapes including `journal_complete`, and
  that revert-conflict warnings still render on the Sync tab.
- `git diff --stat` sanity: no route URL or response-schema changes anywhere.