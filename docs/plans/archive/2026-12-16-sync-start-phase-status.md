# Sync start: live phase status instead of static "Waiting for first entities..."

Date: 2026-12-16 · Status: SHIPPED (commit 4317620)

## Context

After clicking **Run Sync** (or retrying a journal), the Sync tab shows a static
`Waiting for first entities...` hint (`static/js/sync.js:170`) until the first
`entity_progress` SSE frame arrives. In between, the worker runs:

1. `build_entity_index(client)` — 4 throttled Kanka API calls (characters,
   locations, organizations, creatures), each possibly paginated — **the slowest
   phase**, can take tens of seconds or more on large campaigns. No feedback.
2. `client.get_journals(...)` — one call per configured journal type. No feedback.
3. Filter/sort/limit (instant), then `sync_started(total, None)` fires — but the
   web handler (`sync_jobs.on_sync_started`) only emits `status_change('running')`
   and **discards the journal count**.
4. First `_process_journal` → entity discovery (fast, pure string ops) →
   `journal_entities_discovered` → first entity cards.

The retry path (`run_single_journal`) has the same phase-1 gap (index build +
journal fetch) and feeds the same Sync panel, so it benefits from the same fix.

**Goal:** replace the static hint with live phase text so the user sees the sync
is progressing from the moment it starts.

**Decision (confirmed with user):** phases **plus** a per-journal
"Processing journal i/N: 'name'…" line — gives count context when several
journals are queued and fills the brief gap between journals.

## Approach

Add a single new ingest callback `sync_phase(phase, detail)` to the
`IngestCallbacks` contract, emitted at each startup milestone. Wire it through
the existing SSE machinery (new `sync_phase` event type), store the latest phase
on the orchestrator job record (so the status-poll fallback also sees it), and
render it in place of the static hint.

Phases (payload in `detail`):

| phase | when | example text |
|---|---|---|
| `indexing` | before `build_entity_index` | Building entity index — fetching characters, locations, organizations & creatures from Kanka… |
| `fetching_journals` | before `get_journals` | Fetching journals since <cursor>… |
| `discovered` | after filter/limit (replaces discarded `sync_started` total) | 3 new journal(s) to process… |
| `journal` | per journal, before `_process_journal` | Processing journal 2/3: 'Session title'… |

Payload shape (SSE frame + job record): `{'phase': <str>, 'detail': <dict|None>}`.
`detail` keys: `discovered` → `{'total': n}`; `journal` →
`{'index': i, 'total': n, 'name': str}`; `fetching_journals` →
`{'since': cursor-or-null}`. The retry path emits `journal` with
`total=1`; the text helper drops the "i/N" part when `total <= 1`
("Processing journal: 'name'…").

Fallback: if no phase frame has been received yet (e.g. very old buffered state),
keep the current `Waiting for first entities...` text.

## Files to modify

- `kanka_wiki_updater/sync/sync_events.py` — add `sync_phase` to `IngestCallbacks`
  + `default_callbacks`; add `EVENT_SYNC_PHASE = 'sync_phase'` constant.
- `kanka_wiki_updater/sync/ingest_journal.py` — emit phases in `run_ingest` and
  `run_single_journal` (indexing / fetching_journals / discovered [+ journal]).
- `kanka_wiki_updater/sync/sync_orchestrator.py` — `phase` field on the job
  record + `set_job_phase(job_id, phase, detail)`; expose in `get_job_status`
  / `list_jobs` (poll fallback).
- `kanka_wiki_updater/review/web/sse.py` — `_SSECallbackEmitter.sync_phase()`.
- `kanka_wiki_updater/review/web/sync_jobs.py` — `on_sync_phase` handler:
  emitter frame + `set_job_phase`; possibly fold `sync_started` total into the
  `discovered` phase.
- `kanka_wiki_updater/review/web/static/js/state.js` — `syncPhase` state field.
- `kanka_wiki_updater/review/web/static/js/util.js` — pure `syncPhaseText(phaseState)`
  helper (no DOM; mirrors the `isSafeJournalUrl` pattern so bun can import it).
- `kanka_wiki_updater/review/web/static/js/sync-stream.js` — listen for
  `sync_phase` on both main + retry streams → store + `renderSyncContent()`;
  also pick up `job.phase` from the status-poll fallback.
- `kanka_wiki_updater/review/web/static/js/sync.js` — `renderSyncContent`:
  dynamic hint via `syncPhaseText` from util.js.
- `kanka_wiki_updater/review/web/static/css/style.css` — minor styling if needed
  (e.g. subtle pulse on the phase line).
- Tests: `tests/test_sync/test_sync_events.py` (contract key),
  `tests/test_sync/test_ingest_journal.py` (phase emission order),
  `tests/test_sync/test_sync_orchestrator.py` (phase storage/exposure),
  `tests/test_review/test_review_web.py` (phase frame in SSE buffer),
  `tests/js/` (pure `syncPhaseText` mapping).

## Reuse

- `IngestCallbacks` / `merge_callbacks` (`sync/sync_events.py`) — validated
  contract; new key fails loudly if misspelled.
- `_SSECallbackEmitter._append` (`review/web/sse.py`) — buffered frames replay
  on reconnect, so phase state survives SSE drops.
- Orchestrator job record + `get_job_status` (poll fallback in sync-stream.js).
- `sync-empty-hint` CSS class + `renderSyncContent` hint slot (sync.js:170).
- Elapsed timer in the sync header already runs — phase text complements it.
- `tests/js/util.test.js` imports `util.js` pure exports under bun — the new
  helper follows the same pattern.

## Steps

- [x] 1. `sync_events.py`: `sync_phase` callback key + `EVENT_SYNC_PHASE`.
- [x] 2. `ingest_journal.py`: emit phases in `run_ingest` + `run_single_journal`.
- [x] 3. `sync_orchestrator.py`: `phase` field, `set_job_phase`, expose in status APIs.
- [x] 4. `sse.py`: emitter `sync_phase()` method.
- [x] 5. `sync_jobs.py`: `on_sync_phase` wiring (frame + job record).
- [x] 6. Frontend: `state.js` (`syncPhase`) + `util.js` (`syncPhaseText` pure
      helper) + `sync-stream.js` (both streams + poll fallback)
      + `sync.js` dynamic hint.
- [x] 7. CSS polish if needed.
- [x] 8. Tests (contract, emission order, orchestrator, SSE frame,
      `tests/js/util.test.js` for `syncPhaseText`).
- [x] 9. `ruff check . && ruff format . && pytest && bun test`.

## Verification

- `pytest tests/test_sync tests/test_review` — phase emission + frame tests.
- `bun test` — `syncPhaseText` mapping.
- Manual: run sync on a campaign with several journals — Sync tab should show
  "Building entity index…" → "Fetching journals…" → "N new journal(s)…" →
  (optionally "Processing journal i/N: …") → entity cards; retry-journal shows
  the same; disconnect/reconnect mid-sync keeps the latest phase text.