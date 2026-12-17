# Review hygiene cleanup — items 18–23

## Context

Follow-up hygiene pass over review findings 18–23. All items were verified
against the current working tree (some line numbers in the review predate
recent refactors and shifted). Findings 18 is already resolved; 19–23 need
action. Goal: eliminate the remaining hygiene debt without changing behavior
for production callers.

GitNexus impact (upstream) for `db_path`, `state.save_queue`,
`get_last_applied_batch`: all **LOW** risk; grep ground-truth caller lists
included below.

## Item 18 — conftest token leak → ✅ already resolved, no action

`tests/conftest.py:24-41` already uses a session-scoped `pytest.MonkeyPatch()`
with **unconditional** `mp.setenv('KANKA_TOKEN', 'test-token')` + `mp.undo()`
at teardown. No `os.environ.setdefault` remains anywhere in `tests/` (grep
verified). The review item is stale.

## Item 19 — rename `tests/test_sync/test_placeholder_bug_fix.py`

498 lines, 8 test classes, named after a bug ("proposals disappearing on
click") rather than what it tests:

- `TestSSEProposalPushedIncludesJournal`, `TestEntityProgressIncludesJournalName`
  — SSE events carry the real journal name
- `TestFrontendPlaceholderResolution`, `TestFrontendLoadProposalsMatching`,
  `TestFrontendSelectionRestore` — frontend resolves/identifies proposals by
  name + journal
- `TestQueueLockSafety`, `TestAtomicWrites` — serialized, atomic queue writes
- `TestEndToEndPlaceholderFlow`

**Approach (confirmed):** rename via `git mv` to
`tests/test_sync/test_journal_identity.py` — behavior-based name capturing the
common theme (journal identity flowing through SSE events, frontend matching,
and queue persistence). Keep all test bodies unchanged; update the module
docstring; confirm pytest collects the file.

## Item 20 — dedicated `transaction()` / `reset_db()` / `close_all()` tests

New file `tests/test_core/test_db_lifecycle.py`. Existing coverage:
`tests/test_core/test_db_paths.py` covers path plumbing, pool isolation,
`init_db` parent-dir creation, and transaction **rollback** on explicit paths
(`test_transaction_explicit_path_rolls_back_on_error`). Missing:

- [x] `transaction()` **commits** on success (verify writes visible from a
      fresh connection on the default path)
- [x] `transaction()` rollback on the default (non-explicit) path
- [x] `reset_db()` drops **all seven** tables (assert `sqlite_master` empty;
      `db.py:151-160` drops proposals, tree_state, meta, applied_batches,
      processed_journals, known_relation_types, sync_entity_results)
- [x] `close_all()` closes cached connections and clears the thread-local
      pool; calling twice is safe; `sqlite3.ProgrammingError` suppressed
      (`db.py:170-181`)
- [x] `connect()` caching semantics are already covered in test_db_paths.py —
      do not duplicate

Reuse: conftest `state_db` fixture pattern (`tests/conftest.py:8-18`) for
tmp-path isolation + `close_all()` hygiene.

## Item 21 — `llm/providers.py` + `llm/client.py` hygiene

1. **`temperature=0.2` signature defaults** duplicate config defaults
   (`config.LLM_TEMPERATURE`/`GEMINI_TEMPERATURE` both default 0.2,
   `core/config.py:229,235`) — wrappers: `lmstudio_chat` (`providers.py:243`),
   `strata_chat` (`:343`), `opencode_chat` (`:390`), `gemini_chat` (`:419`).
   Direct calls ignore `.env` overrides.
   **Fix:** change all four defaults to `temperature=None`; resolve inside
   `_openai_chat` (`providers.py:160-238`) via
   `config.LLM_TEMPERATURE` and inside `gemini_chat` via
   `config.GEMINI_TEMPERATURE`, both with `is None` checks.
2. **`max_tokens or config...` treats explicit `0` as unset**:
   - `providers.py:189` — `'max_tokens': max_tokens or config.LLM_MAX_TOKENS`
     in the `_openai_chat` payload
   - `providers.py:434` — `'maxOutputTokens': max_tokens or config.GEMINI_MAX_TOKENS`
     in `gemini_chat`
   - `providers.py:231` — same idiom inside a length-error message (cosmetic;
     resolved value will be in scope anyway)
   **Fix:** resolve once at the top of `_openai_chat` / `gemini_chat` with
   `if max_tokens is None`, use the resolved value in payload + error message.
   `chat_json` (`providers.py:505-516`) already normalizes with `is None` —
   leave unchanged. (`config.active_max_tokens()`, `config.py:282-290`, reads
   module-level `LLM_PROVIDER` directly, so it does not fit the wrappers'
   static provider branches; don't reuse here.)
3. **`JSON_BLOCK_RE` re-export** at `llm/client.py:10,15` has zero importers
   (grep-verified: only `synopsis_generator.py:49` imports `LLMError,
   chat_json` from `llm.client`). **Fix:** drop `JSON_BLOCK_RE` from the
   import list and `__all__` in `client.py`; keep the module as the compat
   shim for `LLMError`/`chat_json`.

## Item 22 — `core/state.py` hygiene

1. **`get_last_applied_batch`** (`state.py:238-251`) fetches all rows and
   filters `reverted` in Python. Only production caller: `cli/revert.py:408`.
   **Fix:** push into SQL, mirroring `get_applied_batches` (`state.py:269-270`):
   `SELECT run_id, entries, reverted FROM applied_batches WHERE reverted = 0
   ORDER BY created_at DESC, run_id DESC LIMIT 1` + `fetchone()`. Return shape
   unchanged. Existing tests `tests/test_core/test_state.py:317-346`
   (skip-reverted behavior) must keep passing.
2. **`save_queue` plain-list compat branch** (`state.py:160-175`) — no
   production callers: `routes_review.py:97,110,134,184,270` and
   `routes_meta.py:82` all pass wrapped dicts from `load_queue()`;
   `queue_manager.save_queue` (`queue_manager.py:78-90`) wraps lists itself
   (its only callers are tests: `test_placeholder_bug_fix.py:255,267`).
   **Confirmed: remove.** Drop the `isinstance(data, list)` branch; make
   `save_queue` fail loudly (`TypeError`) on non-dict input instead of
   silently persisting a list, and update the docstring to the wrapped-only
   contract. Migrate the ~8 plain-list call sites in
   `tests/test_core/test_state.py:55,64,72,85,105,114,132` to wrapped dicts
   (`{'proposals': [...], '_tree_state': ...}`). Rewrite
   `test_save_queue_wraps_plain_list_preserving_tree_state` (state.py:80-96)
   against `queue_manager.save_queue`, where the wrap+preserve behavior now
   lives (test is at `tests/test_core/test_state.py:76`). `queue_manager.save_queue`'s list-wrapping shim
   (`queue_manager.py:78-90`) stays — documented review-layer API; its test
   caller (`test_placeholder_bug_fix.py:255,267` → post-rename
   `test_journal_identity.py`) keeps working through the shim.
3. **`unmark_journal_processed`** (`state.py:313-329`) id-miss → title
   fallback: already documented in the docstring; review itself notes
   "arguably resolved". **No action.**

## Item 23 — `core/db.py` `db_path()` side effect

`db.py:62-70`: `db_path()` runs `os.makedirs(base, exist_ok=True)` on every
call. Callers (grep ground truth): `db.connect()` (`db.py:104`),
`relation_types.tracker_db_path` (`relation_types.py:65-73`, used at `:99`
and `:260` — both flows call `init_db(path)` before `connect`, so dir
creation stays covered), and `tests/test_core/test_db_paths.py:31,37,43`
(two tests **assert** the side effect).

**Fix — separate resolution from side effect:**

- [x] `db_path()` becomes pure (drop `os.makedirs`)
- [x] `connect()` ensures the parent dir exists before `sqlite3.connect`
      (`os.makedirs(os.path.dirname(path) or '.', exist_ok=True)`) — covers
      both default-resolved and explicit paths; update the connect docstring
      (explicit-path note "parent directory must already exist")
- [x] `init_db()` (`db.py:130-145`): drop its now-redundant `makedirs` calls —
      `transaction()` → `connect()` covers creation; docstring behavior
      unchanged
- [x] Update `tests/test_core/test_db_paths.py:34-45`: assert `db_path()` is
      pure (no dir created); keep/add coverage that `connect()`/`init_db()`
      create the directory

## Files to modify

- `tests/test_sync/test_placeholder_bug_fix.py` → `git mv` to
  `test_journal_identity.py` (item 19)
- `tests/test_core/test_db_lifecycle.py` — **new** (item 20)
- `kanka_wiki_updater/llm/providers.py` (item 21)
- `kanka_wiki_updater/llm/client.py` (item 21)
- `kanka_wiki_updater/core/state.py` (item 22)
- `kanka_wiki_updater/core/db.py` (item 23)
- `tests/test_core/test_db_paths.py` (item 23)
- `tests/test_core/test_state.py` (item 22, if compat branch removed)

## Reuse

- `get_applied_batches` SQL pattern (`state.py:269-270`) for the WHERE
  pushdown
- conftest `state_db` fixture (`tests/conftest.py:8-18`) for db-lifecycle
  tests
- `_connection_manager` / `transaction()` (`db.py:117-140, 195-204`) —
  already the single transactional entry point

## Verification

- [x] `ruff check .` and `ruff format .` (line length 120)
- [x] `pytest` full suite — watch `tests/test_core/test_state.py`,
      `test_db_paths.py`, `test_db_lifecycle.py`, `tests/test_cli/test_revert.py`,
      `tests/test_llm/`
- [x] `bun test` sanity (no frontend changes expected, but item 19 rename
      touches a file that reads frontend sources)
- [x] GitNexus `detect_changes()` before commit to confirm affected scope
- [x] Manual smoke: `python -m kanka_wiki_updater.review.web` starts and
      serves the three tabs

## Decisions (confirmed with user)

1. Item 19: rename to `tests/test_sync/test_journal_identity.py` (single
   behavior-based file; no split).
2. Item 22: remove the `state.save_queue` plain-list compat branch and migrate
   tests to the wrapped format.