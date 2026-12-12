# Plan: Migrate JSON State Files to a Single SQLite Database

## Status

Complete. Phases 1–3 executed; Phase 4 (finalize) completed. Execute the phases below **in order**, one LLM session per phase.
Each phase is small enough to run in a 100k-token context window with the
listed files loaded.

## Problem

Persistent state is spread across five plain JSON files under `DATA_DIR`
(`pending_changes.json`, `sync_state.json`, `applied_log.json`,
`processed_journals.json`, `known_relation_types.json`). Known weaknesses:

1. **Crash safety** — `state._save` (`core/state.py:97-126`) uses tmp+`os.replace`
   but no `fsync`, and its exception fallback is a non-atomic direct write
   (reintroduces torn writes exactly when the disk is failing).
2. **Concurrency** — `_queue_lock` (`core/state.py:22-25`) is process-local and
   only guards `pending_changes.json`; `applied_log`, `processed_journals`,
   `sync_state`, and `RelationTypeTracker.save()` (`sync/relation_types.py:166-176`)
   are unlocked load-modify-save → lost updates between the sync thread and the
   Flask UI.
3. **Corruption = silent data loss** — `_load_plain`/`_load` return defaults on
   corrupt JSON; a corrupt queue is wiped, corrupt processed IDs re-trigger
   every journal.
4. **Audit log grows quadratically** — `applied_log.json` is rewritten in full
   per append (`core/state.py:190-207`).
5. **Split-path bug** — web routes write via import-time `state.QUEUE_FILE` but
   read via call-time `queue_manager._queue_path()` (`review/queue_manager.py:54-59`);
   breaks isolated-HOME tests and can write fixture data into the real `DATA_DIR`.
6. **`log_applied_batch` is dead code** — no production caller; `cli revert`
   cannot work; its tests are skipped.

## Decisions (confirmed with user)

- **Migrate fully to SQLite** — single DB, WAL mode, per-thread connections.
- **Fresh start is acceptable** — no migration of existing JSON data; old JSON
  files are ignored (left on disk), and the DB is created empty on first run.
- **Concurrency model** — only one sync process at a time, but proposals may be
  approved/rejected in the web UI *while* a sync is running. SQLite's
  single-writer serialization + `busy_timeout` is the required locking; the
  process-local `_queue_lock` is deleted.

## Target design

Single DB file `kanka_wiki_updater.db` in `config.DATA_DIR`, schema (created by
`core/db.py::init_db`):

```
CREATE TABLE proposals (
    id            INTEGER PRIMARY KEY,   -- queue order = row order
    payload       TEXT NOT NULL,         -- full proposal dict as JSON
    status        TEXT,                  -- denormalized for filtering
    proposal_type TEXT                   -- denormalized for filtering
);
CREATE TABLE tree_state (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    payload TEXT NOT NULL
);
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,              -- lastSync, last_scraped_at, schema_version
    value TEXT
);
CREATE TABLE applied_batches (
    run_id     TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    entries    TEXT NOT NULL,            -- applied entries as JSON
    reverted   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE processed_journals (
    journal_id INTEGER PRIMARY KEY,
    title      TEXT
);
CREATE TABLE known_relation_types (
    label TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 1
);
```

Connection strategy (`core/db.py`): one connection per thread, cached per
`(thread, db_path)`, created lazily. On open: `PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON`.
Writes run in `BEGIN IMMEDIATE` transactions via a `with connect():` context
manager. DB path is resolved **at call time** from `config.DATA_DIR` (never a
module-level constant) so tests can redirect storage by patching
`config.DATA_DIR` — this is what kills the split-path bug.

Public API is preserved everywhere so call sites in `ingest_journal.py`,
`revert.py`, and the CLI keep working without changes:
`get_last_sync`, `set_last_sync`, `load_queue`, `update_queue`,
`save_queue(data, path=None)`, `append_to_queue`, `log_applied_batch`,
`get_last_applied_batch`, `mark_batch_reverted`, `get_processed_journal_ids`,
`mark_journal_processed`.

## Phase overview (execute in order)

| # | Plan file | Scope | Ends with |
|---|-----------|-------|-----------|
| 1 | `docs/plan/sqlite_phase_1_core_storage.md` | `core/db.py` + `core/state.py` rewrite + `test_state.py` + `state_db` fixture | `pytest tests/test_core/test_state.py` green; web/review tests known-red |
| 2 | `docs/plan/sqlite_phase_2_relation_types.md` | `sync/relation_types.py` DB backing + `test_relation_types.py` | `pytest tests/test_sync/test_relation_types.py` green |
| 3 | `docs/plan/sqlite_phase_3_queue_web_reset.md` | `review/queue_manager.py`, `review/web/__init__.py`, `cli/reset_to_first.py`, conftest fixtures, `test_review_web.py`/`test_review_main.py`; wire `log_applied_batch` | `pytest tests/test_review/` green |
| 4 | `docs/plan/sqlite_phase_4_finalize_revert.md` | `cli/revert.py` verify, `test_cli/test_revert.py`, sync pipeline tests, dead-code cleanup, full suite + smoke test | full suite green, migration done |

## Definition of done

- `pytest` fully green with no skips related to this migration.
- No code references to the five JSON filenames (`pending_changes.json`,
  `sync_state.json`, `applied_log.json`, `processed_journals.json`,
  `known_relation_types.json`) except `reset_to_first.py`'s optional
  clean-up message and docs.
- `state._load` / `state._save` / `state._load_plain` / `_queue_lock` /
  `QUEUE_FILE` / `SYNC_FILE` / `APPLIED_LOG` / `PROCESSED_FILE` removed.
- Manual smoke test passes (see Phase 4).

## Out of scope

- Migrating existing JSON data into the DB (fresh start per user).
- `PRAGMA user_version`-based migrations (stamp `schema_version` in `meta`
  only, for future use).
- Periodic `VACUUM` / `integrity_check` startup policy (single-user scale).
