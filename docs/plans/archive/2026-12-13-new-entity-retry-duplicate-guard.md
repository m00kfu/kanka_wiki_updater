# Guard: retrying a partially-applied `new_entity` proposal must not duplicate the entity (H2)

## Context

When `apply_proposal` fails partway through a `new_entity` proposal, the web
route persists the partial mutations and returns 409 with the proposal still
`pending` (`review/web/__init__.py:320-354`). Retrying re-enters the
`new_entity` branch (`sync/sync_engine.py:322-352`), which unconditionally
calls `getattr(client, f'create_{entity_type}')(proposal['entity_name'], ...)`
and never checks `proposal.get('created_entity_id')`. Second click → **second
entity in Kanka**; the first is orphaned (the proposal's
`created_entity_id` gets overwritten with the new one, so revert can only
undo the duplicate).

### Verified mechanism

1. `apply_proposal` `new_entity` branch: creates the entity, records
   `created_local_id` / `created_kind` / `created_entity_id` on the proposal
   dict (sync_engine.py:341-344).
2. A later failure (relations phase exception, unreadable id, etc.) fills
   `errors` → result `{'ok': False, ...}` (sync_engine.py:640-646).
3. `update_status` route: carries the mutation keys
   (`created_local_id`, `created_kind`, `created_entity_id`,
   `relation_results`) onto the reloaded proposal, `save_queue`s them,
   returns 409, status stays `pending` (`review/web/__init__.py:331-354`).
   The `sync_proposal` route (`review/web/__init__.py:434-460`) has the same
   in-place mutation + `save_queue` shape.
4. Retry → `apply_proposal` again → branch recreates the entity → duplicate.

### Decisions (user, 2026-12-13)

- **Minimal scope:** creation guard only. Relation-phase re-application on
  retry (409 / duplicate relations) is out of scope — existing 409 error
  text already directs manual cleanup; can be a separate report.
- **Id-unreadable edge:** block the recreate with an actionable error (see
  step 2), don't leave the silent-duplicate behavior.

### Impact analysis (GitNexus)

`apply_proposal` upstream impact: **LOW** (0 graph-tracked callers; the web
routes call it dynamically). Guard belongs in the engine — one fix covers
`update_status`, `sync_proposal`, and any future caller (same philosophy as
the H1 empty-synopsis guard).

## Approach

At the top of the `new_entity` branch in `apply_proposal`, before the create
call:

1. **Reuse case** — `if proposal.get('created_entity_id'):` → skip creation,
   keep the recorded id, append detail
   `Reusing entity '{name}' created in a previous attempt (entity_id=N)`,
   and **fall through** to the relations phase (it already reads
   `created_entity_id` for `new_entity`, sync_engine.py:396-402, so a retry
   after partial relation success completes normally).
2. **Id-unreadable case** — `elif proposal.get('created_local_id'):` (entity
   was created, but the response had no readable `entity_id` — known Kanka
   quirk per AGENTS.md) → skip creation and **early-return**
   `{'ok': False, 'message': "Cannot apply proposal for '{name}': the entity
   was created in a previous attempt but its entity_id could not be read.
   Resolve the entity in Kanka (or delete the draft) and update the proposal,
   or reject it.", 'warnings': []}`. Early return avoids the relations
   phase's misleading "no entity_id available" error stacking on top.

No route changes: `created_*` keys are already persisted by both routes, and
`_register_created_entity` already registers created entities in the shared
index even on partial failure.

## Files to modify

- `kanka_wiki_updater/sync/sync_engine.py` — the guard in the `new_entity`
  branch (sole code change).
- `tests/test_sync/test_sync_engine_new_entity_retry.py` (new) — engine-level
  retry tests, MagicMock-client pattern from `test_sync_engine_guard.py`.
- `tests/test_review/test_review_web.py` — one route-level test: a proposal
  that already carries `created_entity_id` applied via
  `POST /api/proposals/<i>/status` does **not** call `create_*`.

## Reuse

- Test harness: `make_client()` / proposal-dict pattern in
  `tests/test_sync/test_sync_engine_guard.py`; route-test mocking pattern
  (`mock.patch` of `KankaClient` + `build_entity_index`) in
  `tests/test_review/test_review_web.py:71-99`.
- H1 guard block (sync_engine.py:281-300) as the structural template.

## Steps

- [x] 1. Add the `created_entity_id` skip-and-reuse guard at the top of the
  `new_entity` branch (fall through to relations with a reuse detail).
- [x] 2. Add the `created_local_id`-without-id early-return guard with the
  actionable message.
- [x] 3. Engine tests:
  - retry with recorded `created_entity_id` → `create_character` not called,
    `ok=True`, message mentions reuse;
  - retry with recorded id + one `relation_change` → `create_relation` uses
    the recorded id (no new entity);
  - `created_local_id` without `created_entity_id` → no create call,
    `ok=False`, message mentions the unreadable id;
  - regression: first attempt (no `created_*` keys) still creates.
- [x] 4. Route test: queue a `new_entity` proposal pre-loaded with
  `created_entity_id`; `POST .../status approved_all` → 200/applied and
  `create_character.assert_not_called()`.
- [x] 5. `ruff check .` + `ruff format .` + full `pytest`.
- [ ] 6. GitNexus `detect_changes()` before commit; archive this plan to
  `docs/plans/archive/` (same name).

## Verification

- `pytest tests/test_sync/ tests/test_review/` green, then full suite.
- Manual: queue a `new_entity` proposal with relations; force a relations
  failure; approve → 409 with partial `created_*` persisted; approve again →
  single entity on Kanka, relations applied, proposal becomes `applied`.