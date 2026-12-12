# Phase 2 — Relation Types onto the DB

Run after `docs/plan/sqlite_phase_1_core_storage.md` is complete. Migrate
`RelationTypeTracker` from its own JSON file (`known_relation_types.json`)
to the `known_relation_types` + `meta` tables of the shared DB.

## Context budget

Load these files (≈900 lines — well within a 100k context):

- `kanka_wiki_updater/sync/relation_types.py` (333 lines) — main rewrite target
- `kanka_wiki_updater/core/db.py` — from Phase 1 (connection/schema helpers)
- `kanka_wiki_updater/core/state.py` (257 lines) — reference for DB usage
- `tests/test_sync/test_relation_types.py` (467 lines) — update
- `tests/conftest.py` (103 lines) — reuse `state_db` fixture

## Goal

The tracker persists to the same SQLite DB as `state` (table
`known_relation_types`, plus `meta.last_scraped_at`). Its public surface is
unchanged so `queue_manager.py` (which builds the tracker at import and calls
`load`/`save`/`enrich_proposals`) keeps working.

## Changes

### 1. `kanka_wiki_updater/sync/relation_types.py`

- Keep `DEFAULT_RELATION_TYPES`, `SYMMETRIC_RELATIONS`,
  `INVERSE_RELATIONS`, `is_symmetric_relation`, `get_inverse_label`, and the
  `_data_dir()` helper (still used for the default `data_dir`).
- Delete the JSON persistence: `_PERSISTENCE_FILE`, `_path()`.
- `RelationTypeTracker.__init__(self, data_dir=None)` — unchanged signature;
  store `self.data_dir`. Derive the DB path from it:
  `os.path.join(self.data_dir, 'kanka_wiki_updater.db')` (call
  `from ..core import db as core_db`; fall back to the same
  import-compat pattern already used in this module).
- `load()` — open a read connection to the DB (create it if missing via
  `core_db.init_db()`), then:
  - `self.known_types = {label: count}` from
    `SELECT label, count FROM known_relation_types`;
  - `self._last_scraped_at` from `meta` key `last_scraped_at`;
  - on `sqlite3.DatabaseError`/`OSError`: fall back to empty `known_types`
    (keep current lenient behavior — this module's failure mode is
    "start with defaults", which is safe because Phase 1's
    `init_db()` creates the tables).
- `save()` — write transaction:
  - `DELETE FROM known_relation_types` then insert every
    `(label, count)` row (small table; delete-and-insert is simplest and
    keeps ordering semantics);
  - upsert `meta` key `last_scraped_at` (stringified float as today).
- `add_type(label)` / `merge_new_types(labels)` — update in-memory dict as
  today; **do not** write to the DB (callers decide when to `save()`),
  preserving current semantics.
- `seed_defaults()` — unchanged (operates on in-memory dict; caller saves).
- `load_from_client(client)` — unchanged except it still ends with
  `self.save()`.
- `ensure_seeded(data_dir=None)` — replace the
  `os.path.exists(known_relation_types.json)` check with:
  - open the DB (init if missing),
  - seed defaults **only if** `SELECT COUNT(*) FROM known_relation_types`
    is 0 (mirrors "file exists even if empty → leave as-is": an existing
    table with zero rows after a reset is treated as already-initialized —
    do NOT re-seed if the table exists at all; check table existence via
    `sqlite_master` and only seed when the table does not exist *or* when
    it exists with rows? No: preserve exact current semantics —
    seed only when the table does **not** exist yet. If the table exists
    (even empty), return False.)
  - `init_db()` already creates the table, so "table exists" is always
    true after init — therefore `ensure_seeded` becomes: create DB if
    missing, then `SELECT COUNT(*)`; if 0 → `seed_defaults()` + `save()`
    and return True, else return False. This matches the old behavior for
    the normal cases (fresh install → seed; existing data → no-op).
- Delete the `import json` / `import os`-only usage if nothing else needs
  them (`os` is still needed for `os.path.join`).

### 2. `tests/test_sync/test_relation_types.py`

Update the persistence-related tests (the ones that write/read
`known_relation_types.json` or pass `data_dir='data'`) to use
`tmp_path` + the `state_db` fixture pattern:

- `RelationTypeTracker(data_dir=str(tmp_path))` — loads/saves from
  `tmp_path/kanka_wiki_updater.db`.
- Tests for `ensure_seeded`:
  - fresh dir → seeds defaults (table empty → True);
  - after seeding → second call returns False and does not re-seed
    (counts unchanged);
  - after user added a type and saved → `ensure_seeded` returns False and
    keeps the custom type.
- Keep all pure-logic tests (`is_known`, `suggest_similar`,
  `get_sorted_labels`, `is_symmetric_relation`, `get_inverse_label`,
  `enrich_proposals`) unchanged.
- If a test monkeypatches `_PERSISTENCE_FILE` or `_path()`, delete that
  pattern — it no longer exists.

Do not touch `tests/test_review/*` or `tests/test_sync/test_ingest_callbacks.py`
in this phase.

## Verification

```bash
cd /home/m00kfu/projects/kanka_wiki_updater
.venv/bin/python -m pytest tests/test_sync/test_relation_types.py -q
.venv/bin/python -m pytest tests/test_core/test_state.py -q   # regression
.venv/bin/python -m ruff check kanka_wiki_updater/sync/relation_types.py tests/test_sync/test_relation_types.py
```

## Expected test status at end of phase

- **Green:** `tests/test_sync/test_relation_types.py`, `tests/test_core/*`.
- **Known-red (fixed in Phase 3):** `tests/test_review/*` and sync-pipeline
  tests that build queues through `review/queue_manager.py` — still calling
  the deleted `state._load`/`state.QUEUE_FILE` (Phase 3 migrates
  `queue_manager` and the web routes). Do not touch them here.

## Handoff to Phase 3

The whole persistence layer is on SQLite. Next: migrate the queue/web call
sites and the reset CLI, then fix the review tests.
