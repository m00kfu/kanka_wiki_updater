# Fix: New tab misses proposals after sync until manual refresh

## Context

After a sync run completes, the **New** tab sometimes doesn't show all proposals
until the user manually reloads the page.

### Root cause

The SSE stream at `GET /api/sync/output`
(`kanka_wiki_updater/review/web/__init__.py:858-938`) terminates with a bare
`event: end` frame in **two different situations**:

1. The job reached a terminal state (`completed` / `error` / `cancelled`) — the
   real "sync is done" signal (line ~914-921).
2. **Idle timeout**: no SSE frame arrived within `_SSE_IDLE_TIMEOUT`
   (default **15 s**, env `SSE_IDLE_TIMEOUT`, line ~924-926) — even though the
   job is still `running`.

Silent gaps longer than 15 s are common: a single LLM call for one entity emits
no events between `entity_started` ('processing') and `llm_result` — reasoning
models, slow local providers, and 429 retry backoff (up to 8 retries) easily
exceed 15 s. Kanka API `Retry-After` waits do the same.

When case 2 happens, the client `'end'` handler (`app.js:2055-2085`) treats it
as completion:

- sets `_syncEnded = true`, which **blocks reconnection** (`onerror` early-returns, line 1911),
- stops the elapsed timer and shows a premature completion summary,
- calls `loadProposals()` exactly **once** — capturing a mid-sync snapshot.

The ingest thread keeps running and appends the remaining proposals to SQLite
(`state.append_to_queue` in `ingest_journal.py:369/393/421`), but with no live
EventSource and no further refresh, those proposals never reach the New tab.
A manual page reload (`initApp` → `loadProposals`) shows them — matching the
reported symptom ("sometimes", depending on LLM latency).

Server-side ordering is otherwise sound: proposals are committed to SQLite
*before* `proposal_pushed` fires, and `sync_completed` (which flips the job to
terminal) is the last callback — so on a genuine completion the final
`loadProposals()` sees everything. The bug is purely the early stream termination.

### Secondary gap (same symptom, different path)

The `onerror` fallback (`app.js:1910-1924`) polls `/api/sync/status` once when
the connection drops without an `end` event and updates the badge — but never
calls `loadProposals()`, even when it discovers the job already finished. If the
connection drops near completion, the New tab stays stale too.

## Approach

Make the stream end **status-aware** and let the client **reconnect** when the
job is still running:

1. **Server** — in the idle-timeout branch, emit `event: end` **with a data
   payload** carrying the job's current status, e.g.
   `data: {"status": "running", "reason": "idle_timeout"}`. The terminal branch
   keeps its existing `status_change` + `end` frames (optionally add
   `data: {"status": "<terminal>", "reason": "job_finished"}` for symmetry).
   Events are never lost on reconnect: the per-job buffer is a
   `deque(maxlen=500)` that the generator only drains while connected, so
   frames emitted during a gap are still buffered and delivered on the next
   connection.

2. **Client `end` handler** — parse the end payload:
   - status terminal (or payload missing/unparseable → treat as terminal for
     backward compat): current behavior (summary + `loadProposals()`).
   - status `running`: do **not** set `_syncEnded`, do **not** stop the timer,
     do **not** show the summary — instead reconnect a fresh `EventSource` to
     the same `job_id` (with a small guard against rapid reconnect loops, e.g.
     max consecutive reconnects or a short backoff).

3. **Client `onerror` fallback** — when the status poll reports a terminal
   state, also finalize (close EventSource, stop timer, `loadProposals()`)
   instead of only updating the badge.

4. **Retry-journal SSE** (`app.js:1773-1840`) — apply the same status-aware
   end handling so retry runs get the same fix.

## Files to modify

- `kanka_wiki_updater/review/web/__init__.py` — SSE generator `sync_output()`
  (~lines 885-938): status-aware `end` frame on idle timeout.
- `kanka_wiki_updater/review/web/static/js/app.js` —
  - sync `'end'` handler (~lines 2055-2085): reconnect-if-running logic,
  - `syncEventSource.onerror` (~lines 1910-1924): finalize on terminal status,
  - retry `'end'`/`onerror` handlers (~lines 1798-1840): same treatment.

## Reuse

- `_SSECallbackEmitter` buffer semantics (`__init__.py:231-260`) — buffered
  frames survive reconnects; no new buffering needed.
- `GET /api/sync/status` (`__init__.py:959-976`) — already exposes per-job
  status; reuse for the onerror/finalize check.
- Existing `loadProposals()` merge logic (`app.js:2087+`) already handles
  placeholder→server reconciliation; no change needed there.
- `EVENT_*` constants in `sync/sync_events.py` re-exported in `__init__.py`
  — add an `EVENT_END`-style constant only if a new event name is introduced
  (preferred: keep `event: end`, add the data payload — no new event type).

## Steps

- [x] Run GitNexus `impact` on `sync_output` (upstream) before editing, per repo rules.
- [x] Server: emit `event: end` with `data: {"status": ..., "reason": ...}` in
      the idle-timeout branch; add matching payload to the terminal `end` frame.
- [x] Client: refactor the sync `end` handler into a helper
      (`_finalizeSync(status)`) used by both the end event and the onerror
      status-poll path; reconnect when status is `running`.
- [x] Apply the same status-aware handling to the retry EventSource handlers.
- [x] Tests (`tests/test_review/test_review_web.py`):
      - idle-timeout `end` frame carries `"status": "running"` (set
        `SSE_IDLE_TIMEOUT=0`/1 via env or monkeypatch and drive the generator),
      - terminal `end` frame carries the terminal status.
- [x] `ruff check . && ruff format . && pytest`.
- [x] Run GitNexus `detect_changes()` before committing.

## Verification

1. `pytest tests/test_review/ -v` — SSE contract tests pass.
2. Manual: set `SSE_IDLE_TIMEOUT=1` in `.env`, start the web UI, run a sync
   with any provider (every event gap will now exceed the timeout). Confirm:
   - the sync stream reconnects and keeps updating entity cards,
   - when sync truly finishes, the New tab shows **all** proposals without a
     manual page refresh,
   - cancel still terminates cleanly.
3. Manual regression: normal sync with default `SSE_IDLE_TIMEOUT=15` behaves as
   before (single stream, completion summary, full proposal list).
