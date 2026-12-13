# Plan: `core/state.py` review fixes

## Context

Code review surfaced three defects in `kanka_wiki_updater/core/state.py`:

1. **Shared mutable default** (`core/state.py:111`, `core/state.py:144`) — `update_queue` and `save_queue` assign `_DEFAULT_TREE_STATE` *by reference* when no `tree_state` row exists. A `modifier` (or `save_queue` caller) that mutates `data['_tree_state']` corrupts the module-level default **process-wide** — every later caller sees the mutated dict.
2. **Over-broad retry** (`core/state.py:124-127`) — `update_queue` retries on *every* `sqlite3.OperationalError`, including real SQL errors (e.g. bad schema, missing table) which can never succeed on retry. Each retry re-runs the full load-modify-save inside a transaction. `busy_timeout=5000` (set in `core/db.py:82`) already absorbs most lock contention; the retry loop is only a backstop for the residual `database is locked` window.
3. **Duplicate local imports** (`core/state.py:172`, `core/state.py:289`) — `import datetime as _dt` appears function-locally in `log_applied_batch` and `record_entity_result`; move to module top.

Bonus finding: `_default_queue()` (`core/state.py:29-30`) is **dead code** — defined but never called anywhere (verified by grep across the repo), and its `dict(_DEFAULT_TREE_STATE)` is only a shallow copy, so it shares the inner `per_tab` dicts with the module default. It should go (removing it also removes a stale duplicate of the default shape).

## Approach

- Replace the `_DEFAULT_TREE_STATE` dict constant with a **factory function** `_default_tree_state()` that builds a fresh nested dict on each call. A factory beats `copy.deepcopy(constant)` here because the structure is small, fixed, and known — no `deepcopy` import needed, and it's the pattern the review suggested.
- Update the three read sites to call the factory:
  - `load_queue` (`core/state.py:69`) — already does a shallow `dict(...)` copy; switch to `_default_tree_state()` (fully independent).
  - `update_queue` (`core/state.py:111`) — use the factory instead of the shared reference.
  - `save_queue` (`core/state.py:144`) — same.
- Narrow the retry in `update_queue`: re-raise immediately unless the error message indicates lock contention:
  ```python
  except sqlite3.OperationalError as exc:
      if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
          raise
      if _attempt < _MAX_RETRIES - 1:
          time.sleep(0.05 * (2**_attempt))
      else:
          raise
  ```
  (SQLite lock errors surface as "database is locked" / "database table is locked"; checking for `locked`/`busy` covers both.)
- Move `import datetime as _dt` → top-level `import datetime as _dt` (keep the `_dt` alias so existing call sites `_dt.datetime.now(_dt.timezone.utc)` stay untouched), delete both local imports.
- Delete `_default_queue()`.

No public API changes; all function signatures stay identical (AGENTS.md constraint: `ingest_journal.py`, `cli/revert.py`, CLI must not need changes).

## Files to modify

- `kanka_wiki_updater/core/state.py` — all four fixes
- `tests/test_core/test_state.py` — add regression tests

## Reuse

- Existing test fixture `state_db` in `tests/test_core/test_state.py:11` (fresh tmp DB per test) — new tests plug straight in.
- Existing concurrency test `test_concurrent_writers_no_lost_proposals` must keep passing (retry-loop behavior for lock errors unchanged).
- `_connection_manager` / `busy_timeout` in `core/db.py` — unchanged; rationale for fix 2.

## Steps

- [x] 1. `state.py`: replace `_DEFAULT_TREE_STATE` constant with `_default_tree_state()` factory; update `load_queue`, `update_queue`, `save_queue` to call it; delete dead `_default_queue()`.
- [x] 2. `state.py`: narrow `update_queue`'s `except sqlite3.OperationalError` to lock/busy errors only; re-raise anything else immediately.
- [x] 3. `state.py`: move `import datetime as _dt` to module top; remove the two function-local imports.
- [x] 4. `tests/test_core/test_state.py`: add regression tests:
  - default tree state isolation: call `update_queue` with a modifier that mutates `data['_tree_state']` on a DB with no tree_state row, then assert `state.load_queue()` in a *fresh* scenario still returns pristine defaults (and/or assert the module factory returns a fresh nested dict each call).
  - non-lock OperationalError propagates: monkeypatch `db.transaction` (or conn.execute) to raise `sqlite3.OperationalError('no such table: proposals')` and assert it raises immediately (e.g. with a call counter showing no retry).
- [x] 5. Run `ruff check .` + `ruff format .`, then `pytest tests/test_core/test_state.py -v` and full `pytest`.

## Verification

- `pytest tests/test_core/test_state.py -v` — new regression tests pass; existing 25+ tests (incl. concurrency) pass.
- `pytest` — full suite green.
- `ruff check .` — clean.
- Manual sanity: `python -m kanka_wiki_updater.cli revert` still imports/runs (no signature changes).