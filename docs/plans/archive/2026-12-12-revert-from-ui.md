# Plan: Trigger journal-change revert from the web UI

## Context

The revert logic already exists in `kanka_wiki_updater/cli/revert.py` but is only
reachable via CLI (`python -m kanka_wiki_updater.cli revert`). There is no way to
trigger it from the web review UI. Goal: expose journal-change revert in the web
UI at **per-journal granularity** (revert all applied changes from one journal),
after **repairing gaps that make the existing revert incomplete** (see audit).
User-confirmed: include the fixes, per-journal granularity, reset proposals to
pending after revert.

### What exists today (verified)

- **`cli/revert.py`** — full revert implementation:
  - `revert_relation_result()` — undo created/updated/deleted relations (re-fetches current relations, matches by target_id)
  - `revert_update_entry()` — reverses relation results, then restores the synopsis via `client.update_entity_entry(..., previous_entry)`
  - `revert_new_entity_entry()` — deletes a created character/location via recorded `created_kind`/`created_local_id`
  - `main()` — fetches `state.get_last_applied_batch()`, prints summary, `input()` y/n confirm, reverts entries in reverse order, calls `state.mark_batch_reverted(run_id)`
  - **Not web-reusable as-is**: `main()` mixes print output + interactive `input()` confirmation.
- **Batch semantics** (`core/state.py`):
  - `log_applied_batch(entries)` is called from the web route `POST /api/proposals/<i>/status` on every approval — **one batch per approved proposal** (run_id = UTC timestamp).
  - `get_last_applied_batch()` returns the most recent **not-yet-reverted** batch; `mark_batch_reverted(run_id)` flags it.
  - So "revert" = undo the most recent approved change (one entity synopsis + its relation changes, or one new-entity creation).
  - Known limitations (AGENTS.md): reverted batches leave journals marked "processed"; only the most recent unreverted batch is undoable.
- **Web UI** (`review/web/`): Flask app in `__init__.py` (`create_app()`), single-page vanilla-JS frontend (`static/js/app.js`, `templates/index.html`).
  - Tabs: **new / reviewed / sync** (sidebar tree). Sync tab (`renderSyncContent`, app.js:510) has the "Run Sync" button.
  - Patterns to reuse: `apiCall()` wrapper (app.js:895), native `confirm()` for destructive ops (retryJournal, app.js:1432), `showLoading()/hideLoading()`, `showToast()`.
  - Routes hold `_sync_lock` while calling Kanka (e.g. `update_status`, `sync_proposal`) — revert should do the same to serialize against approvals.
- **TUI**: `review/tui/` has only stale `__pycache__` (no tracked sources) — dead code. Web UI is the only live UI. **Out of scope.**
- **Tests**: `tests/test_cli/test_revert.py` (unit tests for the three revert helpers + `main()` flow via mocked `KankaClient` and patched `input`), `tests/test_review/test_review_web.py` (route tests, `app_with_queue` fixture, KankaClient mocked).

## Compatibility audit — `revert.py` vs. current DB/proposal format (verified against live DB)

Live DB: `~/.local/share/kanka_wiki_updater/kanka_wiki_updater.db` — ~250 `applied_batches` rows, all `reverted=0`, one entry per batch (one batch per approval).

**Compatible ✅**
- `applied_batches` schema (run_id/entries/reverted/created_at) + `state.get_last_applied_batch()` / `mark_batch_reverted()` match what revert.py uses.
- Every real `update` entry carries the fields revert.py needs for synopsis restore: `entity_name`, `entity_kind`, `entity_id`, `entity_local_id`, `previous_entry` (all present, non-empty).
- All `KankaClient` methods/signatures revert.py calls exist: `update_entity_entry(kind, local_id, text)`, `get_relations`, `create_relation`, `update_relation(eid, rid, **fields)`, `delete_relation`, `delete_character`, `delete_location`.
- For the recent real data (updates only, `relation_changes=0` everywhere), revert works today — synopsis restore is fine.

**Stale/broken ❌ — revert.py is out of date in 4 ways:**
1. **Relation undo is a silent no-op.** revert.py reads `entry['relation_results']`, but `sync_engine.apply_proposal` never writes that key (repo-wide grep: only revert.py + its test reference it). Relation changes are never reverted. Also, revert.py undoes every relation against `entry['entity_id']`, while apply supports `owner_name` reciprocal changes owned by a *different* entity — recorded results would need `owner_id`.
2. **Created-entity undo can never work.** Route `update_status` (web/__init__.py:246-263) mutates `queue[index]` via `apply_proposal` (sets `created_local_id`/`created_kind`/`created_entity_id`), then re-runs `queue_manager.load_queue()` — a fresh load from SQLite that **discards those mutations** — and logs the unmutated dict. Verified: all 5 `new_entity` batches in the live DB lack the `created_*` keys → `revert_new_entity_entry` always hits its "No record of this entity's Kanka ID" branch.
3. **The `/sync` retry route (web/__init__.py:334) applies changes but never calls `log_applied_batch`** → those changes are unrevertable, and "last batch" can be older than the actual last change.
4. **Kind coverage gap.** `revert_new_entity_entry` handles character (`delete_character`) and everything-else (`delete_location`); sync_engine also creates organizations/creatures, and KankaClient has no delete methods for those.

**Known limitation (document, don't fix):** `previous_entry` is captured at ingest time (ingest_journal.py:406) — wiki edits made in Kanka between ingest and approval get overwritten by the stale restore.

## Approach

**Part A — make the recorded revert data complete (fix audit findings):**
1. `sync/sync_engine.py`: in the relation section, append to `proposal['relation_results']` for each successfully applied change: `{action_taken: 'created'|'updated'|'deleted', target_id, owner_id, previous_relation: {relation, attitude}}` (previous fields captured before mutation).
2. `review/web/__init__.py`: `update_status` — keep the apply mutations (merge `created_*`/`relation_results` from the mutated dict into the logged entry instead of reloading-and-losing them); `sync_proposal` — log an applied batch on success.
3. `core/kanka_client.py`: add `delete_organisation`/`delete_creature` (mirror `delete_character`).
4. `cli/revert.py`: relation undo uses recorded `owner_id`; new-entity undo branches on all 4 kinds.

**Part B — per-journal revert trigger in the UI (user-chosen granularity):**
5. Refactor `cli/revert.py` into a reusable core (no `input()`/printing):
   - `collect_journal_batches(journal_key)` — group all unreverted batches by journal (`_journal_id`, falling back to `source_journal` title for older entries).
   - `revert_journal(journal_key, client)` — revert batches newest-first (entries reversed within each batch), mark each batch reverted, return structured per-entry results.
   - `reset_journal_proposals(journal_key)` — queue proposals from that journal with status `'applied'` → `'pending'` (rejected untouched).
   - CLI `main()`: default keeps last-batch behavior; add `--journal <id-or-title>` for journal scope.
6. Routes in `review/web/__init__.py` (POST under `_sync_lock`):
   - `GET /api/revert/journals` — per journal: title, batch/change counts, entity names, first/last applied timestamps, and `conflicts` — entities also touched by other unreverted batches (reverting would roll back their later updates; non-LIFO warning).
   - `POST /api/revert/journal` with body `{'journal_key': ...}` — execute revert + proposal reset; 404 when the journal has no unreverted batches; returns per-entry results + warnings.
7. Frontend (`app.js`): Sync tab "Applied changes" section — one row per journal (title, N changes / M batches, last applied, danger Revert button). Confirm dialog lists entities + conflict warning; POST → toast with results → refresh list + `loadProposals()`.
8. Tests: sync_engine relation_results recording (create/update/delete + `owner_name` reciprocal); update_status mutation retention; sync_proposal batch logging; journal grouping + POST revert (multi-batch ordering, batch marking, proposals reset to pending, conflict detection); revert tests updated.

## Decisions (user-confirmed)

- **Scope:** include Part A fixes (record `relation_results`, fix mutation loss, log batch in retry route, org/creature deletes).
- **Granularity:** per-journal — revert ALL unreverted batches originating from one journal.
- **Queue state:** proposals from the reverted journal with status `'applied'` reset to `'pending'` (rejected untouched) so they can be re-reviewed/re-applied.
- **Placement:** Sync tab (default; no objection raised).

**Edge case — non-LIFO conflict:** if entity X was changed by an unreverted J2 batch *between* two J1 batches, reverting J1 rolls back X's J2 update too (restore uses the stale `previous_entry`). Mitigation: GET summary computes `conflicts`; UI confirm shows the warning; revert still proceeds best-effort (documented, not blocked).

## Files to modify

- `kanka_wiki_updater/sync/sync_engine.py` — record `relation_results` during apply
- `kanka_wiki_updater/review/web/__init__.py` — fix mutation loss in `update_status`; log batch in `sync_proposal`; two new revert routes
- `kanka_wiki_updater/cli/revert.py` — journal-scoped core (`collect_journal_batches`/`revert_journal`/`reset_journal_proposals`), owner-aware relation undo, 4-kind new-entity undo, `--journal` CLI flag
- `kanka_wiki_updater/core/kanka_client.py` — `delete_organisation`/`delete_creature`
- `kanka_wiki_updater/review/queue_manager.py` — reset-to-pending helper (if not inlined in the route)
- `kanka_wiki_updater/review/web/__init__.py` — fix mutation loss in `update_status`; log batch in `sync_proposal`; `GET /api/revert/journals` + `POST /api/revert/journal`
- `kanka_wiki_updater/review/web/static/js/app.js` (+ `templates/index.html` if needed) — Sync-tab revert UI
- `tests/test_sync/`, `tests/test_review/test_review_web.py`, `tests/test_cli/test_revert.py` — tests

## Reuse

- `state.get_last_applied_batch()` / `state.mark_batch_reverted()` (`core/state.py:189,206`)
- `cli/revert.py` helpers (`revert_relation_result`, `revert_update_entry`, `revert_new_entity_entry`)
- `apiCall()`, `showLoading()`, `showToast()`, `confirm()` pattern from retryJournal (app.js)
- `_sync_lock` serialization pattern from `update_status` route

## Steps

- [ ] A1: `sync_engine.apply_proposal` records `relation_results` (action_taken/target_id/owner_id/previous_relation)
- [ ] A2: fix `update_status` mutation loss; log batch in `sync_proposal`
- [ ] A3: `kanka_client` delete methods for organisation/creature
- [ ] A4: revert.py owner-aware relation undo + 4-kind new-entity undo
- [ ] B1: journal-scoped revert core (`collect_journal_batches`, `revert_journal`, `reset_journal_proposals`) + CLI `--journal`
- [ ] B2: `GET /api/revert/journals` + `POST /api/revert/journal` routes (incl. conflict detection + proposal reset)
- [ ] B3: Sync tab "Applied changes" list + revert flow in app.js
- [ ] B4: tests for A+B; run full suite
- [ ] Manual verification: approve 2+ proposals from one journal (incl. relation changes + a new-entity creation) → revert that journal from the UI → Kanka state correct, batches marked reverted, proposals back in "new" tab

## Verification

- `pytest tests/ -x` — existing revert + web tests stay green, new tests pass
- CLI parity: `python -m kanka_wiki_updater.cli.revert` (last batch) unchanged; `--journal <id>` reverts that journal
- Manual: web UI → approve 2+ proposals from one journal (with relation changes and a new-entity creation) → Sync tab lists the journal → revert → confirm → verify in Kanka: synopses restored, relations undone, created entity deleted; DB shows batches reverted; proposals visible in "new" tab again; conflict warning appears when another unreverted batch touches the same entity