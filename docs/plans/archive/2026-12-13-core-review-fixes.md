# Plan: core review fixes — kanka_client, state, progress

## Context

Code review flagged issues in three core modules:

- **`core/kanka_client.py`**
  - `:99` — final `raise KankaError('Unexpected error in request retry logic')` in `_request` is provably unreachable (every loop path returns or raises). **Decision (user): keep it as a documented safety net.**
  - `:68` — bare `except Exception` around Retry-After date parsing (narrow it).
  - `:287` — undocumented `visibility_id=1` magic in `create_relation`.
  - `:128-141` — `get_journal` swallows **all** `KankaError` into `None`, so a 404 (missing journal) is indistinguishable from an auth failure or server error.
- **`core/state.py`**
  - `:6-8` — module docstring says "six tables"; `db.py` schema has **seven** (`sync_entity_results` is missing from the list; `reset_db` also drops 7).
  - `save_queue(data, path=None)` — `path` is a dead param; no caller anywhere passes it (verified by grep across `kanka_wiki_updater/` and `tests/`).
- **`core/progress.py`**
  - `:52,76` — dead `total == 0` checks: `__init__` clamps `total = max(total, 1)`, so `total` is never 0.
  - stdout is hardcoded (`sys.stdout`) → rendering is hard to unit-test. **Decision (user): add stream injection + tests.**

Caller safety for the `get_journal` change (verified):
- `review/web/__init__.py:1270` wraps the call in `except Exception: src_journal = None` → a re-raised KankaError is still caught, falls through to the name-based lookup / 404.
- `sync/synopsis_generator.py:934` wraps in `except Exception as api_err` → returns `{'ok': False, 'error': f'Cannot fetch journal from Kanka: {api_err}'}`.
So narrowing the swallow **improves** error messages (auth failure now says "Invalid authentication token" instead of misleading "Source journal not found") with no caller changes needed. Web tests mock `client.get_journal` directly — unaffected.

## Approach

### 1. `kanka_client.py`

**`KankaError` gains an optional `status_code`** (backward-compatible — all existing raises/tests use one positional arg):

```python
class KankaError(RuntimeError):
    """Raised when a Kanka operation fails (backward-compatible alias)."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code
```

`_request` passes `status_code=` on its HTTP-status raises: 401, 403, 404, the generic `>= 400` branch, and the 429-exhausted raise. (The `RequestException` and retry-logic raises keep `status_code=None`.)

**`get_journal`** swallows only 404:

```python
try:
    resp = self._request('GET', f'journals/{journal_id}')
except KankaError as exc:
    if exc.status_code == 404:
        return None  # journal does not exist
    raise
```

Docstring updated: returns `None` when the journal does not exist; other KankaErrors (auth, server) propagate.

**Unreachable final raise** — keep, add comment marking it as a defensive safety net for future loop edits (preserves the `-> dict` contract if the loop is ever restructured).

**Narrow the bare except** at the Retry-After date fallback: `except Exception:` → `except (ValueError, TypeError):` (`parsedate_to_datetime` raises those on garbage/empty input; nothing else the surrounding `try` can throw that shouldn't double the delay).

**`visibility_id` magic**: add module constant

```python
# Kanka relation visibility level used for all tool-created relations.
_DEFAULT_RELATION_VISIBILITY_ID = 1
```

`create_relation(..., visibility_id=_DEFAULT_RELATION_VISIBILITY_ID)` — signature default unchanged in value; existing test asserting `body['visibility_id'] == 1` still passes.

### 2. `state.py`

- Module docstring: "six tables" → "seven tables", add `sync_entity_results` to the list.
- `save_queue(data, path=None)` → `save_queue(data)`; drop the "*path* is accepted for backward compatibility but ignored" NOTE from the docstring. No callers pass `path` (verified).

### 3. `progress.py`

- Remove dead checks: `_render`'s `... if self.total else 0` → plain `min(int((self.done / self.total) * 100), 100)`; `finish`'s `if self.total == 0: return` deleted. (`total` is clamped ≥ 1 in `__init__`.)
- Stream injection: `def __init__(self, total: int, stream=None) -> None` with `self._stream = stream if stream is not None else sys.stdout`. `_check_unicode`, `mark_done`, and `finish` write via `self._stream` instead of `sys.stdout`. Default behavior identical (tests using `capsys` keep passing since default is still `sys.stdout`).
- New tests in `tests/test_core/test_progress.py` using `io.StringIO`: `mark_done` output lands in the stream, `\r`-overwrite content, `finish` ends with `\n`, unicode/ASCII bar selection unaffected.

### 4. New/updated tests

- `tests/test_core/test_kanka_client.py`:
  - `KankaError('x').status_code is None`; `KankaError('x', 404).status_code == 404`.
  - `_request` 404 response → `KankaError.status_code == 404` (extend/next to existing 404 test).
  - `get_journal`: mock `_request` raising `KankaError('Resource not found', 404)` → returns `None`; raising `KankaError('Invalid authentication token', 401)` → propagates.
- `tests/test_core/test_progress.py`: StringIO injection tests (above).

### 5. Optional doc touch-up

- `AGENTS.md` core/db.py row says "reset_db() (drops all six tables)" — it drops seven. One-word fix while we're here (include unless told not to).

## Files to modify

- `kanka_wiki_updater/core/kanka_client.py` — KankaError.status_code, `_request` status codes + narrow except + safety-net comment, `get_journal` 404-only swallow, `_DEFAULT_RELATION_VISIBILITY_ID`.
- `kanka_wiki_updater/core/state.py` — docstring table count/list, drop dead `path` param.
- `kanka_wiki_updater/core/progress.py` — dead `total == 0` checks, `stream` injection.
- `tests/test_core/test_kanka_client.py`, `tests/test_core/test_progress.py` — new tests.
- `AGENTS.md` — optional "six tables" → "seven tables".

## Reuse

- Existing `KankaError` raise sites and `pytest.raises(KankaError, match=...)` tests — signature stays backward-compatible.
- `tests/test_core/test_progress.py` existing structure (plain classes, `capsys`) — new tests follow the same style.
- `db.py` `CREATE TABLE` list (7 tables) as the source of truth for the state.py docstring.

## Steps

- [x] 1. `kanka_client.py`: `KankaError(message, status_code=None)`; pass `status_code` on 401/403/404/≥400/429 raises; narrow Retry-After `except Exception` → `(ValueError, TypeError)`; comment the unreachable safety-net raise; add `_DEFAULT_RELATION_VISIBILITY_ID` and use it in `create_relation`; rewrite `get_journal` to swallow only `status_code == 404` (update docstring).
- [x] 2. `state.py`: docstring six→seven tables (+ `sync_entity_results`); remove dead `path=None` param and its NOTE.
- [x] 3. `progress.py`: remove dead `total == 0` checks; add `stream=None` kwarg routing all output through `self._stream`.
- [x] 4. Add tests (KankaError status_code + get_journal 404-vs-401; progress StringIO injection); optional AGENTS.md table-count fix.
- [x] 5. Run `ruff check .` + `ruff format .`, then `pytest tests/test_core/test_kanka_client.py tests/test_core/test_progress.py tests/test_core/test_state.py -v`, then full `pytest`.

## Verification

- `pytest tests/test_core/test_kanka_client.py tests/test_core/test_progress.py tests/test_core/test_state.py -v` — existing + new tests green.
- Full `pytest -q` — 650 passed / 17 skipped baseline + new tests.
- `ruff check .` + `ruff format --check .` — clean.
- Behavior spot-check: `python -m kanka_wiki_updater.cli revert` import path untouched (no signature changes outside `save_queue`'s ignored param and `ProgressTracker`'s new optional kwarg).