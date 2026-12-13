# Guard: block approval of LLM-error / empty-synopsis update proposals

## Context

**Bug (H1):** When the LLM call fails during ingest, `ingest_journal.py:398-424` (and the retry-journal path in `review/web/__init__.py:1170-1192`) queues a retryable stub with `'proposed_entry': ''`, `'status': 'pending'`, and an `_llm_error` key. The approve path has **no server-side guard**: `POST /api/proposals/<index>/status` (`review/web/__init__.py:308-358`) calls `sync_engine.apply_proposal()` for `approved_all`/`approved_synopsis_only`, and the update branch (`sync_engine.py`, `elif ptype == 'update':`) unconditionally PATCHes `proposal['proposed_entry']` — i.e. the empty string — via `client.update_entity_entry()`. The frontend only *renders* the error banner (`app.js:395-402`); nothing blocks approval, and the API accepts it regardless of UI state. Approving such a stub **wipes the live synopsis on Kanka** (recoverable only via revert, if noticed).

Intended outcome: approving an update proposal whose synopsis was never generated is rejected at the engine level with an actionable message ("regenerate first"), while the regenerate-then-approve flow keeps working.

**Impact analysis (GitNexus):** `apply_proposal` — LOW risk, 0 upstream symbol refs. Real callers (grep): `review/web/__init__.py:325` (status route), `:440` (`/api/proposals/<index>/sync` route), plus tests. One guard in the engine covers all callers.

## Approach

1. **Engine guard (the fix):** at the top of `apply_proposal()` (`sync/sync_engine.py:253`), before any index build or API call, reject `proposal_type == 'update'` proposals that carry `_llm_error` **or** have an empty/whitespace-only `proposed_entry`. Return the standard failure dict `{'ok': False, 'message': ..., 'warnings': []}` with an actionable message naming the entity and the reason (LLM error text, or "synopsis was never generated"). Both web routes already handle `ok=False`: the status route returns 409 with `sync_message` and leaves status `pending`; the `/sync` route returns `ok: false` without logging a batch.
2. **Keep the regenerate flow unblocked (consistency fix):** the regenerate route (`review/web/__init__.py:646-655`) merges a successful result into the queue entry but **never clears `_llm_error`** — so with the guard in place a successfully regenerated stub would be blocked forever (and the stale error banner would persist in the UI). Clear `_llm_error` on successful regeneration (both `new_entity` and `update` merge branches).
3. **Avoid a manual-edit dead end:** if a user hand-types a synopsis into an error stub via `POST /api/proposals/<index>/edit`, the entry becomes non-empty but `_llm_error` would remain → guard still rejects. Pop `_llm_error` in the edit route when the saved entry text is non-empty (the flag means "content was never generated"; once the user supplies content by any path, it is stale).
4. **Surface the actionable message in the UI:** `apiCall()` (`app.js:1103-1118`) throws away non-OK response bodies, so single-proposal Approve shows only "Error: HTTP 409". Parse the JSON body on failure and prefer `sync_message`/`error` (batch-approve already does exactly this at `app.js:1252-1257` — mirror that logic).
5. **Defense in depth (optional, cheap):** disable the static Approve / Synopsis Only buttons (`templates/index.html:31-32`) when the selected proposal is an error stub (`_llm_error` and empty `proposed_entry`); keyboard shortcuts remain covered by the engine guard.

## Files to modify

- `kanka_wiki_updater/sync/sync_engine.py` — guard at top of `apply_proposal()`.
- `kanka_wiki_updater/review/web/__init__.py` — clear `_llm_error` in regenerate merge branches; pop `_llm_error` in edit route on non-empty text.
- `kanka_wiki_updater/review/web/static/js/app.js` — `apiCall()` surfaces server error message; disable approve buttons for error stubs.
- `kanka_wiki_updater/review/web/templates/index.html` — ids on the two approve buttons (if needed for disabling).
- `tests/test_sync/test_sync_engine_guard.py` (new) — engine guard tests.
- `tests/test_review/test_review_web.py` — route-level tests (409 on error stub; regenerate clears flag).

## Reuse

- `apply_proposal()`'s existing failure contract: `{'ok': False, 'message': str, 'warnings': []}` — status route already persists nothing / returns 409 on `ok=False` (`review/web/__init__.py:344-358`).
- Error-body parsing pattern from `batchApproveJournal()` (`app.js:1252-1257`).
- Existing error-stub shape (`ingest_journal.py:402-424`) defines exactly what the guard must catch.

## Steps

- [x] 1. Add guard in `apply_proposal()` before index build: if `ptype == 'update'` and (`proposal.get('_llm_error')` or not `(proposal.get('proposed_entry') or '').strip()`) → return `{'ok': False, 'message': f"Cannot apply update proposal for '{entity_name}': {reason}. Regenerate the proposal first (Retry button) or edit the synopsis manually.", 'warnings': []}`; `reason` = `_llm_error` text if present else "the synopsis was never generated".
- [x] 2. Regenerate route: `queue[index].pop('_llm_error', None)` in both merge branches after a successful `regenerate_proposal()`.
- [x] 3. Edit route: `proposal.pop('_llm_error', None)` when `entry_text.strip()` is non-empty.
- [x] 4. `apiCall()`: on `!res.ok`, attempt `res.json()` and build the thrown error message from `sync_message`/`error` (fallback: `HTTP <status>`).
- [x] 5. Disable Approve/Synopsis-Only buttons for error stubs in the proposal detail render (re-enable otherwise).
- [x] 6. Tests:
  - Engine: update + empty `proposed_entry` → `ok=False`, message mentions regenerate, `client.update_entity_entry` **not** called; update + `_llm_error` → rejected; `new_entity` with empty `draft_entry` → still proceeds; normal update → proceeds.
  - Route: `POST /status` with `approved_all` on an error stub → 409, `sync_message` present, status stays `pending`; regenerate route clears `_llm_error` (mock `synopsis_generator.regenerate_proposal`).
- [x] 7. `ruff check .` + `ruff format .` + full `pytest`.

## Verification

- `pytest tests/test_sync/test_sync_engine_guard.py tests/test_review/test_review_web.py -v`, then full suite.
- Manual: queue an LLM-error stub (or craft one in SQLite), click Approve in the web UI → expect error toast naming the entity + "regenerate first", synopsis on Kanka untouched, proposal stays pending; click Retry/regenerate → banner clears, Approve succeeds and PATCHes the new synopsis.
