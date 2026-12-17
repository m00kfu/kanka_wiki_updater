# Live progress updates for journal revert

## Context

Reverting a journal from the Sync tab (`revertJournal` in `static/js/sync.js`) shows a
static loading overlay ("Reverting journal changes...") and blocks on a single
`POST /api/revert/journal` until every Kanka mutation finishes. Each entry takes
several throttled API calls (~2.1 s each, `KANKA_REQUEST_INTERVAL`), so a journal
with many changes leaves the UI frozen-looking for minutes with no sign of life.

Goal: stream per-entry status ("3/5 reverted — Alice ✓, now Bob…") while the revert
runs, so the user can see progress in real time.

## Approach

Convert journal revert into a **managed background job with SSE progress**, reusing
the existing two-phase job API + SSE infrastructure that sync and retry-journal
already use. This is the codebase's established pattern for long-running operations
(`retryJournal` → `connectRetryStream` is the closest precedent).

Flow:

1. `POST /api/revert/journal` validates (400/404 unchanged), applies the
   single-active guard (409 if any orchestrator job is running — mirrors
   `_start_ingest_job`), then creates a `revert-*` orchestrator job, attaches the
   SSE buffer, starts a worker thread, and returns `{'job_id', 'status': 'running'}`
   immediately.
2. The worker holds `_sync_lock` for the whole revert (same serialization semantics
   as today vs apply) and calls `revert_journal(..., collect=True, on_progress=...)`.
   `on_progress` emits typed SSE frames per entry: `revert_progress` on entry start
   and entry done, and a final `revert_result` frame carrying the full result dict.
3. Frontend opens `EventSource('/api/sync/output?job_id=...')` (the generic stream
   endpoint works for any orchestrator job) and renders live progress in the loading
   overlay; on terminal `end` it shows the same summary toast as today and refreshes
   the Applied-changes panel + proposals.

### Key decisions

- **`_sync_lock` becomes `threading.RLock()`** (`deps.py`). The worker holds the lock
  for the whole revert, and `_SSECallbackEmitter._append` acquires the same lock from
  the same thread to append frames — a plain `Lock` would deadlock. RLock is a
  drop-in replacement; all other acquire sites are unaffected.
- **Result delivery is dual**: the `revert_result` SSE frame (happy path) **and** the
  worker's return value captured on the job record (`job['result']`, exposed via
  `get_job_status` and `/api/ssync/status`). The fallback matters when the stream
  drops near completion (terminal jobs 404 the stream endpoint) and makes route tests
  race-free: poll status until terminal, then read `result`.
- **Confirmed with user:** progress shows in the loading overlay (not the Applied
  panel), at per-entry granularity only (no per-relation-change events).
- **Progress granularity: per entry (entity)** — `entry_start` / `entry_done` events
  with `{index, total, entity_name, kind, ok, warnings}`. Gaps longer than the 15 s
  SSE idle timeout (one entry with many relation changes) are already handled by the
  existing reconnect-and-replay logic.
- **No cancellation** for revert (mid-revert cancel leaves a half-reverted state);
  out of scope.
- **Behavior change (intended):** reverting while a sync/revert job runs now returns
  409 instead of silently proceeding concurrently (the old route blocked on the lock
  only against apply/regenerate, not against ingest). This prevents interleaved
  Kanka mutations and matches the existing client-side `active` guards.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/cli/revert.py` | `revert_journal(..., on_progress=None)`; call it with `('entry_start'｜'entry_done', payload)` per entry (index/total/entity/kind/ok/warnings). CLI passes nothing → unchanged. |
| `kanka_wiki_updater/sync/sync_orchestrator.py` | `_job_runner` captures body's return value into `job['result']`; `get_job_status` and `list_jobs` include `result`. |
| `kanka_wiki_updater/sync/sync_events.py` | New constants `EVENT_REVERT_PROGRESS = 'revert_progress'`, `EVENT_REVERT_RESULT = 'revert_result'`. |
| `kanka_wiki_updater/review/web/deps.py` | `_sync_lock = threading.RLock()` + comment update. |
| `kanka_wiki_updater/review/web/routes_revert.py` | Route becomes job-launching (guard → create_job → attach_buffer → start_job → `{job_id}`); worker body emits progress frames under the lock, invalidates the entity index, emits `revert_result`, returns the result. |
| `kanka_wiki_updater/review/web/static/js/ui.js` | `showLoading(message, detail, pollStatus = true)` — skip the generic `/api/sync/status` poller when `false` (it would overwrite our custom detail with a stale `jobs[0]` status); add `updateLoading(message, detail)` for in-place overlay text updates. |
| `kanka_wiki_updater/review/web/static/js/sync-stream.js` | New `connectRevertStream(jobId)` + `_finalizeRevert()`: `revert_progress`/`revert_result`/`end`/`onerror` handlers with reconnect cap + status-poll fallback (mirror `connectRetryStream`). Progress list rendered into the loading overlay. |
| `kanka_wiki_updater/review/web/static/js/sync.js` | `revertJournal`: POST → `job_id` → `showLoading(..., false)` → `connectRevertStream`; error toasts for 400/404/409. |
| `kanka_wiki_updater/review/web/static/js/state.js` + `main.js` | Add `hooks.loadAppliedJournals` (sync-stream.js must not import sync.js — cycle; hooks are the established cross-module channel). |
| `kanka_wiki_updater/review/web/static/css/style.css` | `.loading-progress-list` styles (scrollable per-entry rows inside the overlay). |

## Reuse

- `sync_orchestrator.create_job/start_job/get_job_status/list_jobs` — job lifecycle
  (`kanka_wiki_updater/sync/sync_orchestrator.py`).
- `sse.attach_buffer`, `sse._SSECallbackEmitter.emit`, `sse.stream_job_frames`,
  `sse._prune_sync_buffers` — frame buffering + streaming
  (`kanka_wiki_updater/review/web/sse.py`).
- `/api/sync/output` endpoint — streams any orchestrator job; terminal jobs 404
  deliberately (`kanka_wiki_updater/review/web/routes_sync.py:sync_output`).
- Single-active guard pattern from `sync_jobs._start_ingest_job`
  (`kanka_wiki_updater/review/web/sync_jobs.py`).
- `connectRetryStream` / `_finalizeRetry` reconnect + poll-fallback structure
  (`kanka_wiki_updater/review/web/static/js/sync-stream.js`).
- Final toast wording from today's `revertJournal` (`static/js/sync.js`).

## Steps

- [x] 1. `revert.py`: add `on_progress` param + per-entry start/done calls.
- [x] 2. `sync_orchestrator.py`: capture body return value → `job['result']`; expose in
      `get_job_status` + `list_jobs`.
- [x] 3. `sync_events.py`: `EVENT_REVERT_PROGRESS` / `EVENT_REVERT_RESULT` constants.
- [x] 4. `deps.py`: `Lock` → `RLock`.
- [x] 5. `routes_revert.py`: async job launch + worker body (lock, progress frames,
      index invalidation, `revert_result` frame, return result).
- [x] 6. `ui.js`: `showLoading` pollStatus param + `updateLoading`.
- [x] 7. `sync-stream.js`: `connectRevertStream` + `_finalizeRevert` + overlay progress
      list rendering.
- [x] 8. `sync.js` / `state.js` / `main.js`: rewire `revertJournal`; add
      `hooks.loadAppliedJournals`.
- [x] 9. `style.css`: progress-list styles.
- [x] 10. Tests: update `TestRevertRoutes` (async flow via status-poll + `result`);
      add 409 test; add SSE-frames test (patched slow `revert_journal`); add
      `on_progress` test in `tests/test_cli/test_revert.py`; add result-capture test in
      `tests/test_sync/test_sync_orchestrator.py`.
- [x] 11. `ruff check . && ruff format . && pytest && bun test`.

## Verification

- `pytest tests/test_cli/test_revert.py tests/test_sync/test_sync_orchestrator.py
  tests/test_review/test_review_web.py` then full `pytest`.
- `ruff check . && ruff format --check .`; `bun test` for frontend pure logic.
- Manual: run the web UI, apply a multi-entity journal, then Revert it — overlay
  should show entries appearing with ✓/✗ as each finishes, final toast + refreshed
  Applied panel; double-click Revert → second attempt toasts 409; reload mid-revert
  → job continues server-side (no resume UI — known limitation).
- Confirm `EventSource`-in-sync.js and `entity_progress`-in-sync-stream.js source
  assertion tests still pass (they assert unrelated strings).

## Out of scope / known limitations

- No cancel support for revert jobs.
- No resume-UI after page reload mid-revert (job keeps running; panel refreshes show
  final state).
- Per-relation-change events (finer than per-entity) not implemented — the spinner +
  "reverting…" line covers intra-entry activity.