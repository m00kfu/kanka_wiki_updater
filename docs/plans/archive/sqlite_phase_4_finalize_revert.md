# Phase 4 — Finalize: Revert CLI, Remaining Tests, Cleanup, Full Suite

Run after `docs/plan/sqlite_phase_3_queue_web_reset.md` is complete. Close
out the migration: make `cli revert` work against the DB, repair the last
tests, remove dead code, run the full suite, and do the manual smoke test.

## Context budget

Load these files (≈1,200 lines — comfortable in a 100k context):

- `kanka_wiki_updater/cli/revert.py` (184 lines)
- `tests/test_cli/test_revert.py` (240 lines)
- `tests/test_sync/test_sync_pipeline_main.py` (verify only)
- `kanka_wiki_updater/sync/ingest_journal.py` (509 lines, reference —
  should need no changes)
- `kanka_wiki_updater/core/state.py` + `kanka_wiki_updater/core/db.py`
  (reference for the APIs)
- `docs/plan_sqlite_state_migration.md` (Definition of Done checklist)

## Goal

Full suite green; zero references to the old JSON filenames/APIs; manual
smoke test passes.

## Step A — `cli/revert.py` (verify, repair if needed)

It already uses only the preserved public API
(`state.get_last_applied_batch()`, `state.mark_batch_reverted(run_id)`).
Expected changes are **none or trivial** — read the file and confirm:

- It should load `batch = state.get_last_applied_batch()` and use
  `batch['entries']` / `batch['run_id']`. With Phase 3's wiring, the web
  approve path now logs batches, so this becomes functional.
- If it monkeypatches/imports `state._load_plain` anywhere, replace with
  `state.get_last_applied_batch()`.
- If it hardcodes `APPLIED_LOG` or a JSON path, remove it.

## Step B — `tests/test_cli/test_revert.py`

Currently mocks `state` (per the migration research, `tests/test_cli/test_revert.py:6`
mocks the state module). Rewrite to use the real DB:

- Use the `state_db` fixture (from Phase 1 conftest) + the `seed_queue`
  fixture (from Phase 3).
- Seed a batch via `state.log_applied_batch([...])` (or via the web route
  test path), then invoke the revert flow and assert:
  - `get_last_applied_batch()` returns the batch before revert;
  - after revert, `mark_batch_reverted(run_id)` is applied and
    `get_last_applied_batch()` returns `None` (or the next un-reverted
    batch if multiple were logged).
- If revert.py needs a `KankaClient`, mock the client as the existing tests
  do — only the storage layer should use the real DB.

## Step C — Remaining sync-pipeline tests

Run the whole suite and triage:

- `tests/test_sync/test_sync_pipeline_main.py` — it patches
  `DATA_DIR` at line ~14 (`mock.DATA_DIR = str(data_dir)`); check what
  `mock` refers to. If it patches `config.DATA_DIR`, it should still work
  because `state.db_path()` resolves at call time. If it patches a copied
  module attribute (e.g. `sync_pipeline.DATA_DIR`), update it to patch
  `kanka_wiki_updater.core.config.DATA_DIR` (or use `state_db`).
- Any test asserting on disk files (`data/pending_changes.json`,
  `known_relation_types.json`) — switch to `state.load_queue()` /
  tracker assertions.
- `tests/test_sync/test_ingest_callbacks.py` — should pass unchanged
  (uses `state.append_to_queue` public API); only fix if the full-suite run
  shows failures.

## Step D — Dead-code / reference cleanup

- Delete any leftover JSON-compat shims in `core/state.py` (there should be
  none after Phase 1; double-check `save_queue(path=...)` — the `path`
  parameter may now be dropped if no caller passes it; run
  `grep -rn "save_queue" kanka_wiki_updater/ tests/` to confirm).
- `grep -rn "pending_changes.json\|sync_state.json\|applied_log.json\|processed_journals.json\|known_relation_types.json" kanka_wiki_updater/ tests/ --include="*.py"`
  — allowed matches: `reset_to_first.py`'s user-facing message (if kept;
  prefer rewording to "state database") and nothing else. Update docstrings
  that still say "JSON files under DATA_DIR".
- Update `ARCHITECTURE.md` / `README.md` if they describe the JSON files
  (search for `pending_changes.json`; replace with "the SQLite state DB at
  `DATA_DIR/kanka_wiki_updater.db`").
- Update `docs/plan_sqlite_state_migration.md` Status → "Complete".

## Step E — Full suite + smoke test

```bash
cd /home/m00kfu/projects/kanka_wiki_updater
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check kanka_wiki_updater/ tests/
```

Manual smoke (requires `.env` with real Kanka + LLM creds):

1. Run a sync: `python -m kanka_wiki_updater.cli.__main__ sync` (or the
   project's sync entrypoint) → proposals appear in the DB
   (`sqlite3 DATA_DIR/kanka_wiki_updater.db "select count(*) from proposals;"`).
2. Start the web UI (`python -m kanka_wiki_updater.review.web`), approve one
   proposal while a second sync runs; verify no lost updates and that
   `applied_batches` gained a row for the approve.
3. `python -m kanka_wiki_updater.cli.revert` → reverts the most recent
   un-reverted batch and marks it reverted.
4. Restart the UI mid-review; tree state and queue persist.

## Definition of done (from index plan)

- `pytest` fully green with no migration-related skips.
- No code references to the five JSON filenames.
- `state._load` / `state._save` / `state._load_plain` / `_queue_lock` /
  `QUEUE_FILE` / `SYNC_FILE` / `APPLIED_LOG` / `PROCESSED_FILE` removed.
- Manual smoke test passes.

## Handoff

Migration complete. Future state work (schema versioning, `VACUUM`,
integrity checks) builds on `core/db.py` + `meta.schema_version`.
