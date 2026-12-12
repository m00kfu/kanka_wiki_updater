# Phase 1 — Core Storage: `core/db.py` + `core/state.py` rewrite

Run after reading `docs/plan_sqlite_state_migration.md`. This is the
foundation phase: introduce the SQLite layer and reimplement every `state`
function against it. Nothing else in the app is touched yet.

## Context budget

Load these files (≈850 lines total — well within a 100k context):

- `kanka_wiki_updater/core/config.py` (118 lines) — `DATA_DIR` semantics
- `kanka_wiki_updater/core/state.py` (257 lines) — full rewrite target
- `kanka_wiki_updater/review/queue_manager.py` (268 lines) — **read only**:
  confirms which `state` internals are consumed (`state._load`,
  `state.save_queue(path=...)`) so Phase 3 can update them; do NOT edit here
- `tests/test_core/test_state.py` (294 lines) — full rewrite
- `tests/conftest.py` (103 lines) — add a `state_db` fixture

## Goal

`state` reads/writes one SQLite DB. Public function names/signatures are
identical to today so `ingest_journal.py`, `cli/revert.py`, and the CLI never
change. Old JSON internals (`_load`, `_save`, `_load_plain`, `_queue_lock`,
`QUEUE_FILE`, `SYNC_FILE`, `APPLIED_LOG`, `PROCESSED_FILE`) are deleted.

## Changes

### 1. New file `kanka_wiki_updater/core/db.py` (~80 lines)

- `SCHEMA` — the full SQL from the index plan (`proposals`, `tree_state`,
  `meta`, `applied_batches`, `processed_journals`, `known_relation_types`).
  Create ALL tables here (not just the ones Phase 1 uses) so Phases 2-3
  need no schema changes.
- `db_path()` — `os.path.join(config.DATA_DIR, 'kanka_wiki_updater.db')`,
  resolved at call time; `os.makedirs(config.DATA_DIR, exist_ok=True)`.
- `_local = threading.local()` holding `{'connections': {path: conn}}`.
- `connect()` context manager:
  - Returns a cached connection for the current thread + `db_path()`.
  - On first creation: `sqlite3.connect(path, timeout=5.0)` with
    `row_factory = sqlite3.Row`, then `PRAGMA journal_mode=WAL`,
    `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=5000`.
  - As a context manager: on normal exit `conn.commit()`; on exception
    `conn.rollback()`. (Use `with db.connect() as conn:` for writes.)
- `init_db()` — `os.makedirs(DATA_DIR, exist_ok=True)` then
  `CREATE TABLE IF NOT EXISTS ...` for every table; ensure `meta` contains
  `schema_version = 1` (`INSERT OR IGNORE`).
- `reset_db()` — drop all six tables (used by Phase 3's `reset_to_first`).
- `close_all()` — close every cached connection (test hygiene).

### 2. Rewrite `kanka_wiki_updater/core/state.py` (~200 lines)

Delete: `SYNC_FILE`, `QUEUE_FILE`, `APPLIED_LOG`, `PROCESSED_FILE`,
`_queue_lock`, `_load_plain`, `_load`, `_save`, and all the `_tree_state`
migration heuristics.

Keep the module docstring, updated to describe the DB.

Implement (all taking/returning the same shapes as today):

- `get_last_sync()` / `set_last_sync(value)` — `meta` row `lastSync`.
- `load_queue()` — return `{'proposals': [...], '_tree_state': {...}}`:
  - proposals: `SELECT payload FROM proposals ORDER BY id`, parsed per row;
  - tree_state: single row from `tree_state` (default
    `{'per_tab': {'new': {'expanded': [], 'selected_id': None},
                  'reviewed': {'expanded': [], 'selected_id': None},
                  'sync': {'expanded': [], 'selected_id': None}}}`).
- `update_queue(modifier)` — inside one `BEGIN IMMEDIATE` transaction:
  load queue, call `modifier(data)` (mutates in place), persist proposals +
  tree_state back. No lock object — the transaction is the lock.
- `save_queue(data, path=None)` — same transaction pattern. Keep the
  `path=None` parameter for backward compatibility but **ignore it**
  (Phase 3 removes the argument from callers). Accept plain-list `data`
  (legacy) by wrapping into the dict shape, preserving existing
  `_tree_state`.
- `append_to_queue(items)` — implement via `update_queue` (extend
  `proposals`), preserving today's behavior.
- `log_applied_batch(entries)` — `INSERT` one row into `applied_batches`
  (`run_id` = `datetime.now(timezone.utc).isoformat()`, `entries` JSON,
  `reverted = 0`); no-op for empty entries.
- `get_last_applied_batch()` —
  `SELECT run_id, entries, reverted FROM applied_batches ORDER BY created_at DESC, run_id DESC`
  scanning for the first `reverted = 0`; return `None` if none.
- `mark_batch_reverted(run_id)` — `UPDATE applied_batches SET reverted = 1
  WHERE run_id = ?`.
- `get_processed_journal_ids()` — `SELECT journal_id FROM processed_journals`
  → `set[int]`.
- `mark_journal_processed(journal_id, title=None)` — `INSERT OR IGNORE INTO
  processed_journals (journal_id, title) VALUES (?, ?)`.
- `save_proposals_rows(proposals)` / `save_tree_state(tree_state)` — private
  helpers used by `update_queue`/`save_queue` that delete-and-reinsert
  `proposals` rows and upsert the single `tree_state` row. Order is
  preserved by insertion order of `id` (autoincrement).

Note on proposal identity: proposals have no stable UUID today; the web UI
addresses them by **index** (`/api/proposals/<int:index>`). Preserve that
contract — index = position in `ORDER BY id`. Do not add dedup.

### 3. Rewrite `tests/test_core/test_state.py`

Replace the path-monkeypatching pattern (`state.SYNC_FILE = tmp_path/...`)
with the new `state_db` fixture. Cover:

- missing DB → defaults (`load_queue` empty, `get_last_sync` None,
  `get_processed_journal_ids` empty set, `get_last_applied_batch` None);
- `save_queue`/`load_queue` round-trip incl. legacy plain-list input
  preserving `_tree_state`;
- `append_to_queue` appends, order preserved;
- `update_queue` modifier mutates and persists;
- `set_last_sync`/`get_last_sync`;
- `mark_journal_processed` twice → one row (idempotency);
- `log_applied_batch` / `get_last_applied_batch` / `mark_batch_reverted`
  round-trip incl. "already reverted → skip to older batch" and
  "no un-reverted batch → None";
- concurrent writers: two threads calling `append_to_queue` repeatedly →
  no lost proposals (this replaces the lock test);
- corrupt DB (write garbage bytes to the db file, reopen) → reads raise
  `sqlite3.DatabaseError` instead of silently returning defaults (assert the
  raise; do NOT change behavior to swallow it).

### 4. `tests/conftest.py` — add `state_db` fixture

```python
@pytest.fixture
def state_db(tmp_path, monkeypatch):
    """Point state at a fresh SQLite DB in tmp_path."""
    import kanka_wiki_updater.core.config as config
    from kanka_wiki_updater.core import db
    monkeypatch.setattr(config, 'DATA_DIR', str(tmp_path))
    db.close_all()
    db.init_db()
    yield
    db.close_all()
```

Do NOT alter `mock_queue`/`app_with_queue` yet (Phase 3).

## Verification

```bash
cd /home/m00kfu/projects/kanka_wiki_updater
.venv/bin/python -m pytest tests/test_core/test_state.py -q
# plus unaffected core tests:
.venv/bin/python -m pytest tests/test_core/test_config.py tests/test_core/test_mentions.py -q
```

Run ruff on the changed files:
`.venv/bin/python -m ruff check kanka_wiki_updater/core/db.py kanka_wiki_updater/core/state.py tests/test_core/test_state.py`

## Expected test status at end of phase

- **Green:** `tests/test_core/test_state.py`, config/mentions/colors/progress
  (they don't touch state files).
- **Known-red (fixed in Phases 2-3, do not "fix" here):** anything importing
  `review.queue_manager` or `review.web` — they call the deleted `state._load`
  / `_state._save` / `_state._queue_lock` / `state.QUEUE_FILE`. That means
  `tests/test_review/test_review_web.py`, `tests/test_review/test_review_main.py`
  and any `tests/test_sync/*` test that builds a queue through
  `queue_manager.load_queue()`. Run nothing from those directories in this
  phase. If the whole suite is run and fails, that is expected.

## Handoff to Phase 2

State is fully SQLite-backed. `sync/relation_types.py` still uses its own
JSON file — Phase 2 migrates it onto the same DB.
