# Plan: Proposals disappear when clicked during sync

## Root cause (confirmed)

Two independent bugs combine to produce the symptom:

1. **Frontend placeholder mismatch (primary).** SSE `proposal_pushed` events don't carry the journal, so `app.js` creates placeholders with `source_journal: realJournal || 'Syncing...'`. When the sync ends, `loadProposals()` (app.js:1618–1624) tries to replace each placeholder with a server proposal matching `entity_name + source_journal` — but the server's real proposals have the real journal name, so `'Syncing...'` never matches → fallback `serverMap[pKey][0]` substitutes the wrong journal's copy (possibly a non-pending one). The selection-restore (1644–1656) then recomputes `'RealJournal::name'` vs saved `'Syncing...::name'` → mismatch → `selectedIndex = null` → detail pane clears; a non-pending substitution removes the item from the New tab entirely.

2. **Backend write races (secondary, but real data-loss bugs).** `/api/proposals/<int:index>/regenerate` loads `pending_changes.json` *outside* `_queue_lock` (web/__init__.py:392) and saves that stale snapshot inside the lock (web/__init__.py:457) — proposals appended by the in-flight sync between load and save are clobbered. `queue_manager.save_queue` calls the unlocked `state._save` (queue_manager.py:90). And `state._save` is a non-atomic truncate+write (state.py:97–100), so unlocked readers can see torn/partial JSON (masqueraded as "empty" by `_load`'s error fallback — transient vanishing).

Ordering is otherwise safe: disk write always precedes the SSE callback (`append_to_queue` at ingest_journal.py:364/388/415 before `cbs[...]`), so at sync `end` the server *does* have the record — the client just fails to match it.

---

## Phase 1 — Make SSE events carry the real journal (the enabling fix)

**File: `kanka_wiki_updater/review/web/__init__.py`**

- `on_proposal_queued` (≈552–561): add `'journal': proposal.get('source_journal', '')` to the `proposal_pushed` payload.
- `on_new_entity_suggestion` (≈572–580): add `'journal': journal_name` to the payload.

This guarantees the client always learns the real journal from the event itself, instead of guessing via the `syncEntities` lookup (which can be empty/unpopulated early in a sync and is name-only, ambiguous across journals). `'Syncing...'` then only exists as a last-resort fallback.

## Phase 2 — Frontend: correct matching everywhere (app.js)

**File: `kanka_wiki_updater/review/web/static/js/app.js`**

1. **`proposal_pushed` handler (1489):** prefer the event's `data.journal`; keep the `syncEntities` lookup only as fallback:
   `var realJournal = data.journal || <existing syncEntities lookup>;`
   Keep `'Syncing...'` as the final fallback, but it should now be rare.

2. **`selectProposal` placeholder resolution (610–643):** match on `entity_name` **and** `source_journal` (currently name-only at 619–621 — can grab the other journal's proposal). For a placeholder whose journal is still `'Syncing...'`, first try to resolve the real journal via the same `syncEntities` lookup, then match server proposals by `name + realJournal`. When no server match exists yet (sync still running), do **not** fall through to the `'Syncing...'::name` id (641–643): keep the placeholder selected with its *resolved* journal so the saved `selected_id` will match the post-replacement record.

3. **`renderContent` placeholder resolution (292–294):** same name+journal matching fix.

4. **`entity_progress` handler (1455–1463):** the journal back-fill already exists; extend it to also run when `source_journal !== 'Syncing...'` but the entry is still a `_sync_placeholder` (idempotent).

5. **`loadProposals` replacement (1618–1633):** build a helper `resolvePlaceholderJournal(p)` that returns the real journal via `syncEntities` when `p.source_journal === 'Syncing...'`. Match by `entity_name + (resolved) journal`. **Remove the blind `serverMap[pKey][0]` fallback for placeholder entries** — if no server match is found, keep the placeholder in place (server may lag the SSE); only fall back to `serverMap[pKey][0]` when the current entry is *not* a placeholder. This prevents substituting a wrong-journal/non-pending copy that then gets filtered out of the New tab.

6. **`loadProposals` selection restore (1644–1656):** unchanged logic now works because the replaced proposal carries the same `RealJournal::name` the placeholder was saved under (after 1–5). Optionally add a re-run of the journal resolution for the saved id when the restore misses, to survive an edge where the placeholder was saved with `'Syncing...'` before Phase 1 data arrived.

7. **`saveTreeState` race (116–120):** the 500 ms debounce can persist the pre-replacement id *after* `loadProposals()` refetches tree-state. Cheap hardening: in the debounced callback, skip the POST if a `loadProposals()` refetch happened since the timer was scheduled (bump a `treeStateVersion` counter in `loadProposals` and compare in `saveTreeState`).

## Phase 3 — Backend write-safety

**File: `kanka_wiki_updater/review/web/__init__.py`**

- **`regenerate_proposal_route` (391–457):** move `data = queue_manager.load_queue()` inside the `with _state._queue_lock:` block (first statement after `try:`), so load-modify-save is a single atomic unit. This closes the clobber where sync appends between load and save are lost.

**File: `kanka_wiki_updater/review/queue_manager.py`**

- **`save_queue` (79–91):** replace `state._save(_queue_path(), data)` with `state.save_queue(data)` (the locked variant in state.py). Keep the list→wrapped conversion.

**File: `kanka_wiki_updater/core/state.py`**

- **`_save` (97–100):** write to a temp file in the same directory, `json.dump` to it, then `os.replace(tmp, path)` for an atomic rename. Eliminates torn reads for unlocked readers (GET `/api/proposals`, `/` index, `/api/tree-state`) — fixes transient "vanishing" during sync writes. Benefits all files (`sync_state.json`, `applied_log.json`, `processed_journals.json`) with no API change.

**Optional hardening (recommended, small):** mutation routes (`/status`, `/edit`, `/relation`, `/sync`, `/regenerate`) currently validate only `index >= len(queue)` — a concurrent second tab/CLI writer could shift indices. Add an optional identity guard: client sends `entity_name` (+ `source_journal`) with mutations; server verifies against `queue[index]` and returns 409 on mismatch. Client (`approveProposal`, `rejectProposal`, save/edit/relation handlers) includes these fields. If scope needs trimming, defer this — Phase 1–3 fixes the reported symptom; this guards the rarer cross-tab case.

## Phase 4 — Tests

**New: `tests/test_sync/test_ingest_callbacks.py`** (extend, using existing `app_with_queue` / `mock_queue` fixtures per the research):

- `TestSyncWhileReviewing::test_proposal_pushed_payload_includes_journal` — drive `on_proposal_queued`/`on_new_entity_suggestion` via a seeded `_sync_jobs` job; assert the buffered `proposal_pushed` frame contains the real `journal`.
- `TestSyncWhileReviewing::test_regenerate_does_not_clobber_concurrent_appends` — seed queue with N proposals; start a thread that appends a proposal via `state.append_to_queue`; POST `/api/proposals/<i>/regenerate`; assert the appended proposal still exists afterward (regression for the load-outside-lock bug). Use a monkeypatched `synopsis_generator.regenerate_proposal` returning `{'ok': True, ...}`.

**New: `tests/test_review/test_review_web.py`** (extend):

- `test_save_queue_preserves_concurrent_appends` — call `queue_manager.save_queue` while another thread appends; assert both survive (regression for unlocked save).
- `test_state_save_is_atomic` — monkeypatch to assert a temp-file + `os.replace` write (or, functionally: interrupt mid-write and assert the target path is never truncated; simplest is asserting `_save` writes via a temp path).

**Frontend:** the existing skipped JS-string test (test_review_web.py:452–456) asserts `proposal_pushed` appears in app.js; keep/strengthen it to assert `data.journal` handling. Full client logic remains untested (no JS harness in repo) — note this in the PR; rely on manual verification below.

## Phase 5 — Manual verification

1. Run sync while the web UI is open; as new proposals stream in, click each immediately.
2. Confirm the detail pane shows real data (not blank), selection persists through the `end` refresh, and nothing leaves the New tab.
3. Same-name entities in two different journals: confirm each placeholder resolves to its own journal's proposal.
4. During a sync, click `Regenerate` on an early proposal; after sync completes, confirm later proposals are still in the queue file (grep `pending_changes.json`).
5. Refresh — everything still present (as before).

## Suggested order

Phase 1 → Phase 2 (the disappearance fix) → Phase 3 (data-safety) → Phase 4 tests → Phase 5 verify. Phases 1–3 are independent and can be landed separately; Phase 4/5 validate each.
