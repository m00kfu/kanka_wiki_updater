# Plan: Regenerate proposals for skipped entities

> **Status:** ✅ Shipped (verified in code + test suite, archived 2026-12-12)

## Context

In the latest journal sync, two characters (Hulda, Wigluf) were **skipped**: the LLM
decided they had "no meaningful change" in the journal (`_no_proposal` → status
`skipped` in `ingest_journal.py:426`), so **no proposal was queued** for them.

Problem: skip outcomes are only kept in the in-memory sync progress (SSE stream) —
lost on page reload/server restart. There is currently **no way to regenerate a
proposal for a skipped entity**; only queued proposals can be regenerated
(`/api/proposals/<i>/regenerate`), and the whole journal can be re-run
(`/api/sync/retry-journal`, which itself has a cursor bug — see below).

Decisions already confirmed with the user:
- **Gentle force**: regeneration adds a reviewer-override note to the LLM prompt —
  propose even minor updates if the entity is meaningfully involved; skip only if
  truly absent.
- **Hulda/Wigluf recovery**: user will restore a backup and handle manually (no
  scan-by-entity fallback needed).

## Approach

1. **Persist per-entity sync outcomes** in a new SQLite table so skipped entities
   remain actionable after reload.
2. **New "gentle force" prompt mode** in the shared synopsis generator.
3. **New web endpoint** that re-runs proposal generation for one (journal, entity)
   pair and queues the result for review.
4. **Sync-tab UI panel** listing persisted skipped entities with a Regenerate
   button, following the existing Applied-changes panel pattern.
5. **Fix the retry-journal cursor bug** found during investigation: it looks up
   journals with `since=lastSync`, so after a completed sync the cursor has
   advanced and already-processed journals can't be found.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/core/db.py` | Add `sync_entity_results` table to `SCHEMA` (journal_name, entity_name, status, error_message, run_id, updated_at; PK = journal+entity); add DROP to `reset_db()` |
| `kanka_wiki_updater/core/state.py` | `record_entity_result()` (upsert) + `get_entity_results(status=, journal_name=, limit=)` |
| `kanka_wiki_updater/sync/synopsis_generator.py` | `_REVIEWER_OVERRIDE_NOTE` constant; `force=False` param on `_build_prompts()`, `build_synopsis_proposal()`, `propose_update()` (pass-through) |
| `kanka_wiki_updater/review/web/__init__.py` | Record entity outcomes in both `on_llm_result` handlers (main sync + retry); new `GET /api/sync/entity-results` + `POST /api/sync/regenerate-entity`; remove `since=` from retry-journal lookup |
| `kanka_wiki_updater/review/web/static/js/app.js` | `skippedEntitiesSectionHtml()` panel + `loadSkippedEntities()` + `regenerateSkippedEntity()`; hook into tab switch, sync-end, and both sync render paths |
| `kanka_wiki_updater/review/web/static/css/style.css` | Panel styles mirroring `.applied-changes` |
| `tests/test_core/test_state.py` | record/get/upsert tests |
| `tests/test_review/test_review_web.py` | Endpoint tests: queued / still-skipped / LLM-error / unknown journal / unknown entity / missing params; outcomes recorded |
| `tests/test_sync/test_sync_pipeline.py` | Force-note appears in prompt when `force=True`; absent otherwise |

## Reuse

- `build_synopsis_proposal()` (synopsis_generator.py:526) — returns a
  queue-ready proposal dict, or `None` on no-change, or `{'_llm_error': ...}`.
- `build_entity_index()`, `find_mentioned_entities()`, `RelationTypeTracker`
  (ingest_journal) — entity resolution exactly as the sync pipeline does it.
- `KankaClient.get_journal(id)` / `get_journals()` (no `since`) — journal lookup.
- `appliedChangesSectionHtml()` / `loadAppliedJournals()` (app.js:655-709) — UI
  pattern to mirror; `showToast()`, `apiCall()`, `escapeJs/escapeJsHtml()` exist.
- `state.append_to_queue()` — queueing; `db.transaction()` pattern from state.py.

## Endpoint behavior (`POST /api/sync/regenerate-entity`)

Body `{'journal': '<name>'}` (or `journal_id`) + `{'entity': '<name>'}`:
1. Locate journal by id or name — **without** the cursor filter.
2. Resolve entity: prefer entities actually mentioned in the journal text
   (`find_mentioned_entities`), fall back to exact name match in the index.
3. Run `build_synopsis_proposal(..., force=True)`.
4. Outcomes: proposal → queue it + record `done`; `None` → record `skipped`,
   respond "still skipped"; `_llm_error` → record `error`, surface message.
   404 for unknown journal/entity, 400 for missing params.

## Steps

- [ ] 1. db.py: table + reset_db drop
- [ ] 2. state.py: record/get functions
- [ ] 3. synopsis_generator.py: force note + pass-through params
- [ ] 4. web: record outcomes in both on_llm_result handlers; two new endpoints; retry-journal `since` fix
- [ ] 5. Frontend: skipped-entities panel + Regenerate button + refresh hooks
- [ ] 6. Tests (state, endpoints, force prompt) + full suite green
- [ ] 7. Manual check: start web UI, confirm panel renders; (user restores backup to test Hulda/Wigluf live)

## Verification

- `pytest tests/ -x -q` — full suite (573 existing + new).
- `ruff check` on changed files.
- Manual: Sync tab shows persisted skipped entities after a sync; Regenerate on a
  skipped entity queues a proposal (appears in New tab) or reports "still skipped".
- Existing DBs get the new table automatically on next `init_db()` (web startup);
  no migration needed (CREATE TABLE IF NOT EXISTS).