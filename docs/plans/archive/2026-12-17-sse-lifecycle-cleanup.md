# SSE Lifecycle Cleanup (UI audit item 10)

## Context

`.docs/ui-audit-2026-12-17.md` item 10 groups seven findings across the review-web SSE
lifecycle. Items 1–9 of the audit's fix list have already shipped (see `git log`:
quick-wins, in-flight guards, tree-state flush, unsaved-edit protection); this is item 10.
The audit's line numbers predate the `sync.js` → `sync-stream.js` split and later refactors,
so every fix below is re-mapped to the **current** code.

Scope: pure frontend JS (`sync-stream.js`, `sync.js`) + one Flask module (`sse.py`).
No Python state schema, no Kanka writes, no new dependencies.

## Findings → fixes (mapped to current code)

### M2 — close-before-open (`static/js/sync-stream.js`, `connectSyncStream`)
`connectSyncStream(jobId)` assigns `state.syncEventSource = new EventSource(...)` without
closing a previous stream. Race (audit): the server emits terminal `status_change` + `end`
as two events; a Run click in that window starts a fresh stream while the old one is open —
the old stream's `end` handler then `_finalizeSync`s and freezes the **new** run's UI with
the old summary.
**Fix:** at the top of `connectSyncStream`, close + null any live `state.syncEventSource`
(same pattern the cancel path in `sync.js` runSync and `retryJournal` already use). Single
choke point — the idle-timeout reconnect timer already closes first (no-op here), and any
future caller is covered.

### M3 — terminal-status propagation, retry path (`sync-stream.js`)
`_finalizeRetry()` toasts `Journal re-sync complete` (success) unconditionally:
- retry `end` handler parses `endStatus` but calls `_finalizeRetry()` with no args;
- retry `onerror` poll path finalizes on `completed`/`error`/`cancelled` with the same
  success toast;
- retry `status_change` terminal branch covers only `'completed' || 'error'` — `'cancelled'`
  updates neither badge nor timer.

**Fix:**
- `_finalizeRetry(status, error)`: `'error'` → error toast (append `error` when present);
  `'cancelled'` → warning toast; otherwise (incl. legacy bare-`end` empty status) → the
  existing success toast. Keep `hideLoading`/`renderSyncContent`/`loadProposals` on all paths.
- retry `end` handler: parse the whole payload, pass `(endStatus, endData.error)`.
- retry `onerror` poll: pass `(job.status, job.error)`.
- retry `status_change`: add `'cancelled'` to the terminal branch (badge + `stopElapsedTimer`).

### M4 — poll-handle tracking (`sync-stream.js`)
Neither fallback poller stores its `setInterval` handle:
- `_pollSyncStatusUntilDone(jobId)` (sync overflow) — survives `_finalizeSync`; after
  Cancel → Run, the stale poller finalizes the **new** run when the old job goes terminal.
- `_pollRevertStatusUntilDone(jobId)` (revert overflow) — `resetRevertUi` clears flags but
  not the poll; audit race: revert A's poller finalizes revert B's run (hides B's overlay,
  toasts A's result).
- `_findStatusJob(data, jobId)` silently falls back to the **newest** job when the searched
  id is gone — acts on the wrong job.

**Fix:**
- Module-level `var _syncPollHandle = null; var _revertPollHandle = null;`
- Both pollers: store the handle; clear any existing handle before starting (one poller at
  a time); clear the handle when the job goes terminal (inside the callback).
- `_finalizeSync`: clear `_syncPollHandle` (every finalize path kills the poller).
- `_finalizeRevert` + `resetRevertUi`: clear `_revertPollHandle`.
- `connectSyncStream` top (alongside the M2 close): clear `_syncPollHandle` — kills the
  cancel→run race. Safe for the reconnect-timer path (poller is null there: it only starts
  when the reconnect limit is exceeded, which replaces further reconnects).
- `_findStatusJob(data, jobId, allowNewest)`: exact-match by default; pass `true` only in
  the sync `onerror` path (keeps today's best-effort recovery; running jobs are never
  evicted, so the fallback is a dead-code safety net there). Exact-match callers get
  explicit null handling:
  - sync poller: existing `if (!job || ...) → _finalizeSync(job ? job.status : 'error')` ✓
  - retry `onerror`: `!job` → `_giveUpRetry()` (job record gone = unrecoverable; avoids a
    pointless 404-reconnect loop)
  - revert `onerror`: `!job` → `_finalizeRevert('error')` (short-circuit, same reason)
  - revert poller: existing `_finalizeRevert(job ? job.status : 'error')` ✓

### M6 — stale UI on run failure (`sync.js`, `runSync`)
`runSync` wipes `state.syncEntities` / `syncJournalOrder` / `syncPhase` **before**
`await apiCall('/api/sync/run', 'POST')`. On failure (`apiCall` toasts and returns null)
the function returns without re-rendering — the panel keeps the previous run's cards and
badge, and any later re-render (tab switch, background reload) renders an empty panel from
cleared state.
**Fix:** move the three wipes to **after** the `if (!result || !result.job_id) return;`
check. Failure leaves the UI untouched (the error toast already came from `apiCall`).
Ordering within the synchronous block is safe — no event handlers can interleave.

### M7 — retry active-job check (`sync.js`, `retryJournal`)
`retryJournal` has no active-job guard: the error-triggered Re-sync button is visible while
the main sync may still run; the retry stream writes the same `state.syncEntities` and
renders through the same hooks, fighting the main panel. (Batch-approve's analogue is the
`beginApply()` in-flight guard.)
**Fix:** at the top of `retryJournal`, before `confirm()`:
```js
if (state.currentSyncJob && state.currentSyncJob.status === 'running') {
  showToast('A sync is already running — wait for it to finish before re-syncing a journal', 'warning');
  return;
}
```

### M14 — server-side dedup (`sse.py`, `stream_job_frames.generate`)
Confirmed duplicate delivery: `set_entity_status` (sync_orchestrator.py:155-157) injects
`entry['name'] = key[1]` / `entry['journal_name'] = key[0]`, and `sync_jobs.py` calls
**both** `set_entity_status(...)` and `emitter.entity_progress(...)` for every transition
(`on_entity_started`:38-40, `on_journal_entities_discovered`:44-45, `on_llm_result`:60-68,
`on_journal_completed`:110-111). The generator drains emitter frames from the buffer, then
replays orchestrator progress for keys not in `seen_progress_keys` (empty per generator) →
every transition is delivered **twice** per client (double render, double reconnect-reset).

**Decision — mark drained frames' keys as seen (audit's first option), do NOT drop the
replay loop:** replay entries carry `name`/`journal_name`, so the loop is genuinely useful
for reconnect recovery (buffer frames are consumed destructively — see M15) and for direct
`set_entity_status` callers (tests). Dropping it would lose both.
**Fix:** in the drain loop, when a frame starts with `event: entity_progress`, parse its
data JSON; if `name` + `journal_name` are present, add `(journal_name, name)` to
`seen_progress_keys` (the exact key format `set_entity_status` stores). Small helper, e.g.
`_progress_key_from_frame(line) -> tuple | None`. Frames without `name` (e.g. the
`journal_complete` marker) yield None → nothing marked; no orchestrator entry exists for
them anyway. Note: `on_new_entity_suggestion` sets orchestrator `'done'` **without** an
emitter frame → replay delivers it once (not a duplicate — the UI card flips to done). Keep.

### M15 — docstring honesty (`sse.py`)
Both docstrings claim reconnecting clients get a "full buffer replay", but `buffer.popleft()`
is destructive: frames drained by a previous generator instance are gone forever. After a
page reload mid-sync, gap `proposal_pushed`/`sync_phase` frames are lost (proposals recover
via `/api/proposals`; the live placeholder flow doesn't). Two concurrent consumers of one
`job_id` split frames.
**Fix (docstring only — the audit's scope; the `Last-Event-ID` cursor stays future work):**
- Module docstring "Buffer tradeoff" paragraph: describe actual behavior — frames are
  consumed destructively per generator; reconnect replays only frames still in the buffer
  plus orchestrator entity-progress state (which **is** recoverable); lost frame types and
  the single-consumer assumption; `maxlen=500` overflow drops oldest silently.
- `stream_job_frames` docstring: "resumes from the buffer plus progress replay" → same
  correction (buffer remainder + full entity-progress replay; entity progress survives
  because `set_entity_status` state is replayed, not because frames are retained).

## Files to modify

| File | Changes |
|---|---|
| `kanka_wiki_updater/review/web/static/js/sync-stream.js` | M2 (close-before-open + poller clear), M3 (retry terminal status), M4 (poll handles, `_findStatusJob` opt-in fallback) |
| `kanka_wiki_updater/review/web/static/js/sync.js` | M6 (defer state wipe), M7 (retry running-sync guard) |
| `kanka_wiki_updater/review/web/sse.py` | M14 (drain-frame key marking), M15 (docstrings) |
| `tests/test_review/test_review_web.py` | new SSE dedup test + frontend source-assertion class |

## Reuse

- Existing close patterns: cancel path in `sync.js` runSync, `retryJournal`'s
  `state.retryEventSource` close, `_finalizeSync`/`_finalizeRevert` cleanup — mirror them.
- `_findStatusJob` / `_SYNC_RECONNECT_LIMIT` / `state.syncReconnects` — keep the existing
  idle-reconnect architecture; M4 only adds handle tracking + an opt-in fallback flag.
- `set_entity_status` key format `(journal_name, entity_name)` (sync_orchestrator.py:133-158)
  — the dedup helper must produce exactly this tuple.
- Test fixtures: `stream_sse_job` (tests/conftest.py:125), `_start_fake_job` /
  `test_client_disconnect_does_not_cancel_job` direct-generator pattern
  (tests/test_review/test_review_web.py:460-560), frontend source-assertion classes
  (`TestInflightGuardSources`, `TestTreeStateSources` — fetch `/static/js/*.js`, string/count
  + `js.index` ordering assertions).
- `apiCall` (api.js) already toasts failures and returns null — M6 needs no extra toast.

## Steps

- [x] 1. `sync-stream.js` M4: add `_syncPollHandle`/`_revertPollHandle` module vars; store +
      clear in both pollers; clear in `_finalizeSync`, `_finalizeRevert`, `resetRevertUi`.
- [x] 2. `sync-stream.js` M4: `_findStatusJob(data, jobId, allowNewest)` — exact match by
      default, `allowNewest=true` only at the sync `onerror` call site; add `!job`
      short-circuits in retry `onerror` (`_giveUpRetry`) and revert `onerror`
      (`_finalizeRevert('error')`).
- [x] 3. `sync-stream.js` M2 + M4: `connectSyncStream` top — close + null live
      `state.syncEventSource`, clear `_syncPollHandle`.
- [x] 4. `sync-stream.js` M3: `_finalizeRetry(status, error)` per-status toasts; retry
      `end` passes `(endStatus, endData.error)`; retry `onerror` poll passes
      `(job.status, job.error)`; retry `status_change` terminal branch includes
      `'cancelled'`.
- [x] 5. `sync.js` M6: move the three state wipes below the start-success check in
      `runSync`.
- [x] 6. `sync.js` M7: running-sync guard toast at the top of `retryJournal`.
- [x] 7. `sse.py` M14: `_progress_key_from_frame` helper + mark drained `entity_progress`
      keys in `seen_progress_keys` inside the drain loop.
- [x] 8. `sse.py` M15: rewrite module docstring "Buffer tradeoff" paragraph +
      `stream_job_frames` docstring to describe destructive consumption, recoverable entity
      progress, lost frame types, single-consumer split.
- [x] 9. Tests (tests/test_review/test_review_web.py):
      - M14 dedup: seed a running job whose buffer holds an `entity_progress` frame **and**
        whose orchestrator `progress` holds the matching `(journal, name)` entry; drive the
        generator directly (`test_request_context` + `next(gen)` pattern); assert the key is
        delivered exactly once. Second case: orchestrator entry with **no** buffer frame is
        still replayed (recovery preserved).
      - Frontend source assertions (new class, mirror `TestInflightGuardSources`): M2
        close-before-open ordering in `connectSyncStream`; M3 `_finalizeRetry(status` +
        `'Journal re-sync failed'` + `'cancelled'` in retry status_change; M4
        `_syncPollHandle`/`_revertPollHandle` + `clearInterval` calls; M6 wipe-after-check
        ordering via `js.index`; M7 retryJournal running-sync guard. Pick stable markers
        matching the implemented code (existing tests string-match exact source lines).
- [x] 10. `ruff check .` + `ruff format .` + `pytest` + `bun test`.

## Verification

- `pytest tests/test_review/test_review_web.py -v` — existing SSE tests (idle-timeout,
  terminal-status, disconnect) stay green; new dedup + source assertions pass.
- `pytest tests/test_sync/ -v` — callback/emitter tests (incl. `test_ingest_callbacks.py`
  SSE sections) stay green.
- `bun test` — unchanged (no pure-logic JS added; sync-stream.js is DOM-heavy and covered
  by source assertions per existing convention).
- Manual (Sync tab, http://127.0.0.1:5555):
  - Cancel a run, immediately click Run → single EventSource in Network tab, new run's UI
    not finalized by the old stream (M2, M4).
  - Revert journal A, let it finish, revert journal B quickly → B's overlay is not hidden by
    A's stale result (M4) — needs overflow-poll to trigger, so verify via devtools
    `clearInterval` presence if not reproducible live.
  - Server kill / network drop mid-run → toast + Run button usable again; retry after a
    failed journal re-sync shows an error toast, not "complete" (M3, M6).
  - Click Re-sync on a journal while the main sync runs → warning toast, no second stream
    (M7).
  - Devtools Network: one `entity_progress` frame per transition during a normal run (M14 —
    previously doubled).
