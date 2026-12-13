# M1: Refactor `apply_proposal` into structured phase helpers

## Context

`kanka_wiki_updater/sync/sync_engine.py:253-688` — `apply_proposal()` is a ~430-line function with fragile control flow and a side-effecting contract:

- **Partial mutations invisible in the result.** Synopsis failure doesn't stop relation processing (and vice versa); gating uses string matching on two literal messages (`'Cannot resolve' in e or 'Cannot find entity_id' in e`, ~line 389).
- **`details` discarded on failure.** The failure return (~line 680) joins only `errors`; helpful context (reverse-direction relation notes, skip messages) never reaches the user exactly when things go wrong.
- **`'entity_id' in locals()`** (~line 390) — silent-breakage anti-pattern.
- **Four inline `import traceback as tb_mod`** (~lines 348, 526, 562, 584).
- **Two identical `kind_map` dicts** (~lines 302-308, 331-337); dead `kind_param` in the `new_entity` branch.
- **Confusing upsert condition** `elif action == 'create' or not existing:` (~line 504).
- **In-place mutation contract**: `created_local_id`/`created_kind`/`created_entity_id`/`relation_results` written onto the proposal dict; web caller needs a manual carry-over workaround across a queue reload (`review/web/__init__.py:336-343`).

**Decisions (confirmed with user):**
1. **Visibility only** — keep continue-on-error behavior; replace string-matching gate with structured classification; always report both successes and failures.
2. **Keep + document mutation** — proposal dict stays mutated in place; document contract in docstring; no web-route changes.
3. **Additive `details` key** — keep `{ok, message, warnings}` contract; on failure append details to the message AND add a structured `details` list.

## Approach

Pure refactor of `sync_engine.py`; no caller or DB changes.

### 1. Hygiene (no behavior change)
- Module-top `import traceback`; delete the 4 inline imports.
- Single `_KIND_PARAM_MAP = {'character': 'characters', 'location': 'locations', 'organization': 'organisations', 'creature': 'creatures'}` module constant; delete both inline dicts.
- Delete dead `kind_param` computation in the `new_entity` branch.

### 2. Extract `_apply_synopsis(client, proposal) -> dict`
Handles `new_entity` creation (incl. both retry guards: reuse `created_entity_id`, refuse on `created_local_id`-without-id) and `update` synopsis patch. Returns:
```python
{'status': 'ok'|'error'|'skipped'|'blocked', 'details': [...], 'errors': [...], 'fatal': bool}
```
`fatal=True` only for the "cannot resolve entity_id" cases (new entity without `created_entity_id`, update with unresolvable name) — these are the exact conditions the old string-match gate caught. The empty-synopsis/`_llm_error` guard stays in `apply_proposal` (early return before any phase) and remains byte-compatible with `test_sync_engine_guard.py`.

### 3. Explicit entity-id resolution (kill `locals()`)
`entity_id: int | None = None` set explicitly from synopsis outcome / proposal fields; relation phase proceeds only `if entity_id is not None and not synopsis_result['fatal']`. Same behavior, no reflection.

### 4. Extract `_apply_relation_change(client, proposal, rc, apply_entity_id, existing_relations, rels_memo, resolve) -> dict`
One relation change → structured result `{action_taken, target_id, target_name, owner_id, previous, status, message}` where status ∈ `applied|skipped|error|noop`. Internals reused as-is:
- `_rel_target/_rel_owner/_rel_id/_rel_fields` accessors (unchanged)
- self-relation guards, reverse-direction detection, missing-relation-id errors
- `_record_relation_result()` (sync_engine.py:76) — **kept exactly** for the `applied` cases; `relation_results` entry shape unchanged (revert.py depends on it)
- Memoized `rels_memo` invalidation on mutation
- Named upsert predicate replacing `elif action == 'create' or not existing:`:
  ```python
  def _relation_write_action(action, existing):
      """'create' when action is create or no relation exists; 'update' when one does (upsert)."""
  ```
- Per-change try/except keeps HTTP-error capture (the `e.response` status_code branch) so one bad change doesn't abort the loop — same as today.

### 5. Thin assembler `apply_proposal`
Flow: guard → cache warm → `_apply_synopsis` → (if relations enabled & not fatal & entity_id resolved) loop `_apply_relation_change` → assemble.
- Success return: `{'ok': True, 'message': '; '.join(details+warnings), 'warnings': [...], 'details': details}`
- Failure return: `{'ok': False, 'message': errors + ' | ' + details + ' | Warnings: ' + warnings, 'warnings': [...], 'details': details}` — **details now visible on failure** (the fix for the discarded-context issue). `details` key added to all returns (additive; both web routes ignore unknown keys).

### 6. Docstring contract
Document the in-place mutation contract on `apply_proposal` (keys written, why the web caller carries them over a reload), so the workaround at `review/web/__init__.py:336-343` stops being drift-prone tribal knowledge.

## Files to modify

- `kanka_wiki_updater/sync/sync_engine.py` — entire refactor (~253-688 restructured; helpers land above `apply_proposal`)
- No changes to `review/web/__init__.py`, `cli/revert.py`, or DB layer.

## Reuse

- `_record_relation_result()` (sync_engine.py:76) — revert-recording helper, entry shape frozen.
- `_rel_target/_rel_owner/_rel_id/_rel_fields` (sync_engine.py:50-73) — as-is.
- `resolve_entity()`, `_get_or_build_index()`, `build_entity_index()` — untouched.
- Existing tests define the behavior contract and must pass unmodified:
  - `tests/test_sync/test_sync_engine_guard.py` (empty-synopsis guard)
  - `tests/test_sync/test_sync_engine_new_entity_retry.py` (retry guards / H2)
  - `tests/test_sync/test_sync_engine_relation_results.py` (relation_results + created_* recording)
  - `tests/test_review/test_entity_index_cache.py` (rels_memo invalidation)
  - Exception: `tests/test_sync/test_sync_engine_guard.py:86` asserts `set(result.keys()) == {'ok', 'message', 'warnings'}` — this one assertion gets updated to include `'details'` (the only intentional test change; all message-content assertions are `in`-checks and unaffected).

## Steps

- [x] 1. Hygiene: top-level traceback import, `_KIND_PARAM_MAP`, remove dead `kind_param`
- [x] 2. Extract `_apply_synopsis()` with structured `{'status', 'details', 'errors', 'fatal'}` result
- [x] 3. Explicit `entity_id` resolution replacing the `locals()` check; fatal-flag gate
- [x] 4. Extract `_apply_relation_change()` + `_relation_write_action()` predicate
- [x] 5. Rewrite `apply_proposal` as assembler; failure path includes details; add `details` key to all returns
- [x] 6. Docstring: mutation contract documented
- [x] 7. New tests: synopsis HTTP failure → relations still apply + details present in failure result; upsert predicate unit tests
- [x] 8. `ruff check . && ruff format .`

## Verification

- `pytest tests/test_sync/ tests/test_review/test_entity_index_cache.py` — existing contracts green unmodified
- Full `pytest`
- `ruff check .`
- Manual smoke: web UI approve flow (new-entity, update, synopsis-only) if a test campaign is available; verify failure message now includes skip/context details.