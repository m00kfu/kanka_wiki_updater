# Phase 3 — Queue/Web Call Sites + Reset CLI + Review Tests

Run after `docs/plan/sqlite_phase_2_relation_types.md` is complete. Migrate
every remaining JSON-file consumer onto the SQLite-backed `state` API, wire
`log_applied_batch` into the web approve path, and make the review test
suite green again.

This is the largest phase (~2,800 lines of relevant files — still well within
a 100k context). Work through it in the four steps below, verifying each step.

## Context budget

Load these files:

- `kanka_wiki_updater/review/queue_manager.py` (268 lines)
- `kanka_wiki_updater/review/web/__init__.py` (781 lines)
- `kanka_wiki_updater/cli/reset_to_first.py` (166 lines)
- `tests/conftest.py` (103 lines)
- `tests/test_review/test_review_web.py` (1,375 lines)
- `tests/test_review/test_review_main.py` (104 lines)
- Reference (read-only): `kanka_wiki_updater/core/state.py`,
  `kanka_wiki_updater/core/db.py`, `kanka_wiki_updater/sync/ingest_journal.py`
  (uses only the preserved public `state` API — no changes needed)

## Step A — `review/queue_manager.py` (code)

- Delete `_queue_path()` and the `_os`/`Path` imports used only for it.
- `load_queue()` — return `state.load_queue()` (drop the
  `state._load(_queue_path(), ...)` call), then keep the
  `_tracker.enrich_proposals(data['proposals'])` enrichment exactly as today.
- `save_queue(data)` — keep the plain-list wrapping (it calls
  `load_queue()` to preserve `_tree_state`), then
  `state.save_queue(data)` **without** the `path=` argument.
- Everything else in the module (edit/status/relation helpers,
  `add_known_relation_type`) is unchanged.

## Step B — `review/web/__init__.py` (code)

Replace the JSON/lock plumbing with the public `state` API. Every route that
currently does:

```python
with _state._queue_lock:
    data = queue_manager.load_queue()
    ... mutate ...
    _state._save(_state.QUEUE_FILE, data)
```

becomes:

```python
data = queue_manager.load_queue()
... mutate ...
state.save_queue(data)
```

Affected routes (verify each by reading the file):
`update_status`, `edit_proposal`, `update_relation`, `sync_proposal`,
`regenerate_proposal_route`, `update_tree_state`.

Additional changes:

- Module import line: keep `from ..core import config as pkg_config, state as _state`
  (Phase 1 kept `_state` importable; `_state.save_queue` / `_state.load_queue`
  are fine) — but **stop using** `_state._queue_lock`, `_state.QUEUE_FILE`,
  `_state._save`. Prefer `_state.save_queue(data)` for minimal diff.
- In `update_status` (the approve path, ~line 247): after a successful
  `sync_engine.apply_proposal(...)` and the status mutation, call
  **`_state.log_applied_batch([...])`** with the applied proposal(s) so
  `cli revert` becomes functional. Concretely: collect the applied entry
  (the proposal dict) and log a one-entry batch with
  `_state.log_applied_batch([proposal])` inside the same block, before
  `save_queue`. If `sync_result` is None (reject path), do not log.
- Do NOT touch the SSE/sync-job machinery (`_sync_jobs`, `_sync_lock`,
  `_SSECallbackEmitter`, `/api/sync/*`) — it is in-memory and unaffected.
- Keep `_sync_lock` where it protects `KankaClient()` calls (that lock is
  about API throttling, not file state).

## Step C — `cli/reset_to_first.py` (code)

- Replace `_QUEUE_FILE` reading:
  ```python
  from ..core import state
  data = state.load_queue()
  queue = data['proposals']
  ```
  (drop the `json` import and the wrapped/legacy-array handling — the DB
  always yields the wrapped dict).
- `_delete_state_files()` → `_reset_state_db()`: call
  `from ..core import db as core_db; core_db.reset_db()` and print a message
  that state was reset (the DB file itself is kept, tables truncated).
  Update the confirmation prompt text ("Delete stored data files?" →
  "Reset local state database?").
- Keep the dry-run / preview / Kanka API reset logic unchanged.

## Step D — Tests

### `tests/conftest.py`

- `state_db` fixture already exists (Phase 1). Add a helper to seed a queue
  into the DB from a list of proposals:
  ```python
  @pytest.fixture
  def seed_queue(state_db):
      def _seed(proposals):
          from kanka_wiki_updater.core import state
          state.save_queue({'proposals': proposals,
                            '_tree_state': {'per_tab': {}}})
      return _seed
  ```
- Rewrite `mock_queue` / `app_with_queue`:
  - `mock_queue` → build the same two fixture proposals (Vexara the Veiled
    new_entity, Kael Ironfist update) and seed them via `seed_queue`;
    return `(tmp_path, None)` shape or change consumers to the new shape
    (check `test_review_web.py` for how `mock_queue`'s return value is used;
    it is used via `app_with_queue` mostly, and `_load_queue_from_file()`).
  - `app_with_queue` → remove the `config.DATA_DIR` override (the `state_db`
    fixture handles redirection); keep clearing `rw._sync_jobs` /
    `so._jobs` between tests.
  - `_load_queue_from_file()` helper in `test_review_web.py` (line ~9)
    already delegates to `queue_manager.load_queue()` — keep it (rename
    optional), it now reads the DB.

### `tests/test_review/test_review_web.py`

- Most tests are HTTP-level and should pass unchanged once fixtures point at
  the DB. Search for and update any test that:
  - references `_state._save`, `_state.QUEUE_FILE`, `state.QUEUE_FILE`,
    `_queue_lock`, or the temp `pending_changes.json` path directly;
  - asserts on the JSON file contents on disk (read `queue_manager.load_queue()`
    or `state.load_queue()` instead);
  - monkeypatches `config.DATA_DIR` (drop it; `state_db` covers it).
- `_load_queue_from_file()` call sites (lines ~149, 675, 704, 749, 796, 845,
  897, 952, 1007, 1032, 1059) keep working as-is.
- Add a test asserting the approve route calls `log_applied_batch` (mock
  `_state.log_applied_batch` and assert called once for an approve, not
  called for a reject).

### `tests/test_review/test_review_main.py`

- Un-skip `test_log_applied_batch_and_revert_boundaries` (line ~20) and fix
  it to use `state_db` + the real `state.log_applied_batch` /
  `state.get_last_applied_batch` instead of monkeypatching `state.QUEUE_FILE`
  (lines ~48-49, 75). Other skipped tests reference removed
  `has_meaningful_change` functions — leave those skips in place (out of
  scope; they are unrelated to this migration).

## Verification (after each step, then full directory)

```bash
cd /home/m00kfu/projects/kanka_wiki_updater
.venv/bin/python -m pytest tests/test_core/test_state.py tests/test_sync/test_relation_types.py -q   # regression
.venv/bin/python -m pytest tests/test_review/ -q
.venv/bin/python -m ruff check kanka_wiki_updater/review/ kanka_wiki_updater/cli/reset_to_first.py tests/test_review/ tests/conftest.py
```

Also sanity-check no stale references remain:
`grep -rn "QUEUE_FILE\|SYNC_FILE\|APPLIED_LOG\|PROCESSED_FILE\|_queue_lock\|_queue_path\|state\._save\|state\._load" kanka_wiki_updater/ --include="*.py"`

Expected: only `core/state.py`'s new code may legitimately mention
`save_queue`/`load_queue`; no matches for `_save(`/`_load(`/`_queue_lock`.

## Expected test status at end of phase

- **Green:** `tests/test_review/`, `tests/test_core/`,
  `tests/test_sync/test_relation_types.py`.
- **Known-red (fixed in Phase 4):** `tests/test_cli/test_revert.py`
  (mocks the old state module), any sync-pipeline tests that assert on
  `data/pending_changes.json` on disk, `tests/test_sync/test_sync_pipeline_main.py`
  if it patches `DATA_DIR` on a module rather than `config` (verify).

## Handoff to Phase 4

All production code is SQLite-backed and `log_applied_batch` is live.
Phase 4 verifies/repairs the revert CLI and its tests, fixes any remaining
sync-pipeline test, cleans up dead code, and runs the full suite + smoke test.
