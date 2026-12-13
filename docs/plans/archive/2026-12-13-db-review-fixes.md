# Plan: `core/db.py` review fixes

## Context

Follow-up code review (after the `core/state.py` fixes) surfaced two documentation/consistency defects in `kanka_wiki_updater/core/db.py`:

1. **`close_all` docstring overpromises** (`core/db.py:149-158`) — docstring says "Close every cached connection" but the pool is thread-local (`_local.connections`), so only the *current thread's* connections are closed. User decision: **fix the docstring**, not the behavior — every current caller (`tests/conftest.py:16,19`, `tests/test_core/test_state.py:17,20,369,384`, `tests/test_sync/test_relation_types.py` fixtures, `sync/relation_types.py:260` `_restore_data_dir`) runs `close_all()` on the same thread that opened the connections; connections cached in dead threads are reclaimed when the thread exits. A global registry would require closing connections from other threads, which sqlite3 rejects with `ProgrammingError` (silently suppressed today) — a worse failure mode.
2. **Two context-manager styles side-by-side** (`core/db.py:126-146`) — `init_db` and `reset_db` use bare `with connect() as conn:` (sqlite3's own connection CM: implicit deferred transaction, commit-on-exit) while every write path elsewhere uses `db.transaction()` (`_connection_manager`, `core/db.py:92-113`) which starts an explicit `BEGIN IMMEDIATE` and serializes writers. The mixed styles are confusing and `init_db`'s DDL+meta-write doesn't participate in the writer serialization the class docstring promises.

No public API or behavior change is intended for readers; `init_db`/`reset_db` gain writer serialization (strictly safer, no caller-visible difference).

## Approach

- **Fix 1:** rewrite the `close_all` docstring to state precisely: closes all connections cached **by the calling thread**; connections cached by other (still-live) threads are not closed and are reclaimed when those threads exit. Keep the `ProgrammingError` suppression (it covers already-closed connections).
- **Fix 2:** switch `init_db` (`core/db.py:129`) and `reset_db` (`core/db.py:139`) from `with connect() as conn:` to `with transaction() as conn:` so all write paths use the serialized `BEGIN IMMEDIATE` manager. (`executescript` and the DROP statements work fine inside an explicit transaction.)
- **Clarity:** add a note to the `connect()` docstring (`core/db.py:72-84`) that its `with conn:` form uses sqlite3's implicit transaction handling and does **not** take the reserved lock, and that writers should prefer `transaction()`; mention this in the `_connection_manager` class docstring cross-reference is unnecessary — one line in `connect()` suffices. Also move the `from contextlib import suppress` import to module top while touching `close_all` (same cleanup pattern as the `state.py` fix).

## Files to modify

- `kanka_wiki_updater/core/db.py` — docstring fixes + `init_db`/`reset_db` CM switch + top-level `suppress` import

No test changes needed: existing fixtures (`tests/conftest.py`, `state_db` in `tests/test_core/test_state.py:11`, `tests/test_sync/test_relation_types.py`) exercise `init_db`/`reset_db`/`close_all` heavily; the full suite validates the CM switch.

## Reuse

- Existing `_connection_manager` (`core/db.py:92-113`) and `transaction()` (`core/db.py:164-166`) — reused as-is for `init_db`/`reset_db`.
- Existing test suite as the verification harness — no new tests required for docstring changes; the `transaction()` switch is covered by every test that calls `init_db` (nearly all of `test_state.py`, `test_relation_types.py`).

## Steps

- [x] 1. `db.py`: move `from contextlib import suppress` to the module-level imports; rewrite `close_all` docstring to describe thread-local scope accurately.
- [x] 2. `db.py`: switch `init_db` and `reset_db` to `with transaction() as conn:`.
- [x] 3. `db.py`: add one sentence to the `connect()` docstring noting writes should prefer `transaction()` (BEGIN IMMEDIATE serialization) over the bare connection CM.
- [x] 4. Run `ruff check .` + `ruff format .`, then `pytest` (full suite).

## Verification

- `ruff check .` and `ruff format --check .` — clean.
- `pytest -q` — full suite green (650 passed / 17 skipped baseline from the previous commit).
- Manual sanity: `python3 -c "import kanka_wiki_updater.sync.relation_types"` imports cleanly; `sync/relation_types.py` `_restore_data_dir`/`load`/`save` paths unchanged.