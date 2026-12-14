# M9 — Orchestrator job lifecycle: real cancellation, bounded store, single registry

Audit item: `.docs/maintainability-audit-2026-12-12.md` §2 M9 (line 177).
Decisions from planning interview (m00087): **keep + fix the orchestrator** (not drop-it), **409 when a job is already running**, **SSE client disconnect ≠ cancel**.

## Context

`sync_orchestrator.py` and the web layer each keep a job registry, and neither is healthy:

- `sync_orchestrator._jobs` is never evicted → unbounded growth in a long-running Flask process.
- `_next_job_id()` (`sync_orchestrator.py:55-58`) increments the counter **without** `_lock` → duplicate IDs under concurrent starts.
- `start_sync` carries a no-op `global _jobs` (line ~128).
- `cancel_sync` (`sync_orchestrator.py:186-207`) only flips status — it never signals the ingest thread, so "cancel" is inert (the docstring admits the caller must signal separately).
- `_sync_thread`'s error path prints to stderr and sets `status='error'` but stores **no error message** → `get_job_status` can never say *why* a job failed.
- The web layer keeps a **parallel** registry `_sync_jobs` (`review/web/__init__.py:167`) duplicating status/started_at/finished_at/progress, plus a single **global** `_sync_cancelled` Event (`:171`) shared by all jobs (one job's cancel clears/sets state for every job; `run_sync`/`retry_journal` clear it at start, clobbering a running job's cancel).
- The SSE generator's `GeneratorExit` handler (`:975-982`) flips the job to `cancelled` when a client disconnects — while the pipeline keeps running and queueing proposals (tab close looks like cancel but isn't).
- `retry_journal` bypasses the orchestrator entirely (own thread, own registry entry, global event).
- Progress setters are private (`_get_entity_progress`/`_set_entity_status`) yet used across module boundaries.

Intended outcome: one job registry (the orchestrator's), cancellation that actually stops ingest, bounded memory, errors that are reportable, and a web layer that keeps only what's web-specific (SSE frame buffers).

## Approach

### Orchestrator (`kanka_wiki_updater/sync/sync_orchestrator.py`)

Job record gains: `cancel_event` (per-job `threading.Event`), `error` (str | None); status lifecycle `pending → running → completed|error|cancelled`.

1. **Two-phase job API** (fixes the "callbacks fire before `job_id` exists" race the web works around with a `None`-guard emitter):
   - `create_job(id_prefix='sync') -> job_id` — registers the record (`status='pending'`, own `cancel_event`, `error=None`, `progress={}`) under `_lock`, applies eviction.
   - `start_job(job_id, body)` — spawns the daemon thread running `body(cancel_event)`; flips `pending → running`; on return sets `completed` (unless already `cancelled`); on exception stores `job['error'] = f'{type(e).__name__}: {e}'` (plus the existing stderr print) and sets `error` (unless already `cancelled`).
   - `start_sync(callbacks, limit=None) -> job_id` — kept as a convenience wrapper (create + start with the existing `run_ingest` body) so existing callers/tests keep working. **The `cancelled_event` parameter is removed** — the orchestrator owns the event now.
2. **`cancel_sync(job_id)` becomes real**: sets the job's `cancel_event` *and* flips status/`finished_at`. `run_ingest` already checks the event between journals (`ingest_journal.py:495`) and per entity (`:389`), so ingest stops at the next checkpoint. Update the module docstring ("best-effort" → real).
3. **Bounded store**: constants `_MAX_JOBS = 50`, `_TERMINAL_TTL = 3600`. `_evict_locked()` (called from `create_job` and terminal transitions): never evict `running`; evict terminal jobs whose `finished_at` is older than the TTL or that exceed the cap (oldest first by `finished_at`); also reap `pending` jobs older than the TTL (covers create-without-start leaks).
4. **Lock fixes**: counter increment moves under `_lock`; remove the `global _jobs` no-op.
5. **Public progress API**: rename `_get_entity_progress`/`_set_entity_status` → `get_entity_progress`/`set_entity_status` (no private aliases — all call sites are in-repo and get updated).
6. `get_job_status` and `list_jobs` include `error`.

### Web (`kanka_wiki_updater/review/web/__init__.py`)

Web keeps **only** SSE frame buffers; all lifecycle state delegates to the orchestrator.

- `_sync_jobs` → `_sync_buffers: dict[str, deque]` (job_id → frame buffer, `maxlen=500`). Remove `_sync_cancelled` and `_sync_cancel_lock` entirely; remove the `_get_entity_progress`/`_set_entity_status` wrappers (callers use `so.get_entity_progress`/`so.set_entity_status`). Keep `_sync_lock` for buffer-registry access.
- **`run_sync`**: two-phase — `job_id = so.create_job()` → build emitter/callbacks with the real `job_id` (entity progress via `so.set_entity_status(job_id, key, status, **extra)`; the closure `progress` dict goes away) → attach `_sync_buffers[job_id]` → `so.start_job(job_id, run_ingest body)`. `on_sync_completed` stays as a key (run_ingest indexes `cbs['sync_completed']` directly, `ingest_journal.py:527`) but its body becomes a no-op — terminal status is the orchestrator's job. **409 guard**: if any job in `so.list_jobs()` is `running` → `409 {'error': 'A sync job is already running'}`.
- **`retry_journal`**: same two-phase flow — `so.create_job(id_prefix='retry')` + `so.start_job(job_id, retry_body)`; retry_body passes the orchestrator's per-job event to `_process_journal(cancelled_event=...)` and drops its explicit `emitter.status_change('completed'/'error')` calls (the SSE generator emits terminal frames). Same 409 guard. Job ids become `retry-N` (frontend treats ids opaquely — verified in `app.js`).
- **`sync_output` (SSE)**: 404/terminal checks and status polling read `so.get_job_status(job_id)`; progress replay reads `so.get_entity_progress(job_id)`; frames drain from `_sync_buffers`. **Delete the `GeneratorExit` status flip** — a disconnect just closes the stream; the job keeps running and a reconnect resumes (progress replay makes this lossless). `end` frame gains an optional `error` field when status is `error` (additive; `app.js` ignores unknown fields today).
- **`cancel_sync` route**: calls `so.cancel_sync(job_id)`; no global event, no web-side status flip.
- **`sync_status` route**: builds from `so.list_jobs()` + buffer lengths + `error`; `active` = any `running` (now includes retry jobs). Response shape preserved (frontend `_findStatusJob`/polling unchanged) plus additive `error`.
- **Buffer pruning**: helper drops `_sync_buffers` keys unknown to the orchestrator; called from `sync_status` and before attaching a new buffer.

No frontend changes required. (Optional follow-up, out of scope: display `job.error` in the Sync tab.)

## Files to modify

- `kanka_wiki_updater/sync/sync_orchestrator.py` — job API, cancellation, eviction, error storage, public setters.
- `kanka_wiki_updater/review/web/__init__.py` — registry collapse, route rewiring, 409 guards, GeneratorExit fix.
- `tests/conftest.py` — `app_with_queue` clears `so._jobs` + `rw._sync_buffers`; `stream_sse_job` seeds an orchestrator job record + buffer and flips `so._jobs[job_id]['status']`.
- `tests/test_sync/test_sync_orchestrator.py` — rewrite `test_cancelled_event_is_cleared` (param removed); public-setter renames; new tests below.
- `tests/test_sync/test_sync_events.py` — `so._get_entity_progress`/`so._set_entity_status` → public names.
- `tests/test_sync/test_ingest_callbacks.py` — `rw._sync_cancelled` (:171-181, :326-342) → per-job `cancel_event`; `rw._set_entity_status` (:617, :641-642, :672-673) → `so.set_entity_status` with `so._jobs` seeding.
- `tests/test_sync/test_cancel_proposal_rollback.py` (:174, :204) — set the job's `cancel_event` instead of `rw._sync_cancelled`.
- `tests/test_sync/test_process_journal.py` (:83) — local `threading.Event()` instead of `rw._sync_cancelled`.
- `tests/test_review/test_review_web.py` (:419) — drop/migrate `rw._sync_cancelled.clear()`.
- `tests/test_sync/test_placeholder_bug_fix.py` (:462) — `rw._set_entity_status` → `so.set_entity_status`.

## Reuse

- `run_ingest`/`_process_journal` cancellation checkpoints already exist (`ingest_journal.py:389, 495`) — no ingest changes needed.
- `sync_events.ENTITY_STATUSES` validation in `set_entity_status` stays.
- SSE terminal-drain + idle-timeout logic in `sync_output` is kept as-is (only its status source changes).
- Frontend contract (`/api/sync/status` shape, `job_id` opacity, `active` flag for batch-approve guard) is preserved — `app.js` untouched.

## Steps

- [x] 0. GitNexus `impact` (upstream) on: `start_sync`, `cancel_sync`, `_sync_thread`, `_get_entity_progress`, `_set_entity_status`, web `run_sync`/`sync_output`/`cancel_sync`/`retry_journal`, `_sync_jobs`/`_sync_cancelled` consumers. Report blast radius; warn if HIGH/CRITICAL.
- [x] 1. Orchestrator: job record schema (`cancel_event`, `error`, `pending→running`), `create_job`/`start_job` primitives, `start_sync` wrapper (drop `cancelled_event` param), real `cancel_sync`, `_evict_locked` + constants, locked `_next_job_id(prefix)`, remove `global _jobs` no-op, public `get_entity_progress`/`set_entity_status`, `error` in `get_job_status`/`list_jobs`, docstring updates.
- [x] 2. Web: `_sync_buffers` replaces `_sync_jobs`; remove `_sync_cancelled`, `_sync_cancel_lock`, progress wrappers; rewire `run_sync` + `retry_journal` (two-phase, `so.set_entity_status`, 409 guards); `sync_output` reads orchestrator status/progress, delete GeneratorExit flip, add `error` to `end` frame; `cancel_sync` route → `so.cancel_sync`; `sync_status` from `so.list_jobs()`; buffer-pruning helper.
- [x] 3. Migrate conftest + the six test files listed above (mechanical renames/seed swaps).
- [x] 4. New tests:
  - orchestrator: `cancel_sync` sets the event (thread observes it); error stored + returned by `get_job_status`; eviction (cap + TTL via monkeypatched constants; `running` never evicted; stale `pending` reaped); `create_job`/`start_job` two-phase status flow; concurrent `_next_job_id` uniqueness.
  - web: 409 on run-while-running and retry-while-running; cancel route stops a stubbed ingest (event observed); `GeneratorExit` leaves status `running`; `sync_status` reflects orchestrator state incl. `error`; retry job registered in orchestrator registry.
- [x] 5. `ruff format . && ruff check .`; full `pytest`.
- [ ] 6. GitNexus `detect_changes` (compare vs default branch) — confirm only expected symbols/flows affected; then commit. Move this plan to `docs/plans/archive/` when shipped.

## Verification

1. `pytest` — full suite green (expect ~714 passed baseline; new tests added).
2. `ruff check .` clean.
3. Manual (web UI at http://127.0.0.1:5555):
   - Start a sync, hit Cancel mid-run → ingest stops at the next journal/entity boundary; status shows `cancelled`.
   - While a sync runs, POST `/api/sync/run` again → 409.
   - Refresh the tab mid-sync → job keeps running; reconnecting stream resumes and the job completes normally.
   - Induce a failure (e.g. bad `KANKA_TOKEN` after start) → `/api/sync/status` shows `error` **with a message**; SSE `end` frame carries it.
   - Run a journal retry while a full sync runs → 409; after the sync finishes, retry works and is cancellable like a sync.
4. Memory sanity: start many jobs in one process (script or repeated UI runs with monkeypatched small `_MAX_JOBS`) → registry stays bounded.