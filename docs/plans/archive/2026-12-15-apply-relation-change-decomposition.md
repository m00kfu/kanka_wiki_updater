# Decompose `_apply_relation_change` (audit 2026-12-15, P1 item 2)

## Context

- `_apply_relation_change` (`kanka_wiki_updater/sync/sync_engine.py:230-484`) is
  ~255 lines — the largest single function in the package — with deep nesting
  (outer try → action branch → guard chain → per-write try/except).
- Flagged as **P1 item 2** in `.docs/maintainability-audit-2026-12-15.md` (carried
  from the 12-14 audit's P2). The M1 refactor (2026-12-13, archived plan) split
  `apply_proposal` into phase helpers; this is the remaining monolith.
- `_apply_synopsis` (`sync_engine.py:61`) is the model for the split: a helper
  returning a structured result, with the caller staying a thin assembler.
- **Impact analysis (GitNexus): LOW risk.** Single caller — `apply_proposal`
  (same file, depth 1) — plus the `tests/test_sync` module. No external callers;
  the function is private.
- Audit item 3 (reverse-relation fallthrough) is already fixed in current code
  (note + early `noop` return when no forward relation exists; tested at
  `tests/test_sync/test_sync_engine_refactor.py:207-254`). The decomposition
  must preserve that behavior.

## Behavior contract (must be preserved byte-for-byte)

- Result dict shape `{action_taken, target_id, target_name, owner_id, previous,
  status, message, notes}`; `status ∈ {applied, noop, skipped, error}`.
- `proposal['relation_results']` appended via `_record_relation_result` **only**
  on applied mutations (revert tooling depends on it).
- `rels_memo.pop(apply_entity_id, None)` after every mutation.
- All user-facing message strings and `_debug` lines verbatim (the web UI shows
  them; tests assert substrings like `'opposite direction'`).
- Reverse-same-type guard: note appended; early `noop` return **only** when
  `existing is None` — a forward relation still allows a legitimate update.
- Self-relation guards in both delete and upsert paths (different messages —
  keep both).
- Outer catch-all: unexpected exceptions → `status='error'`,
  `message='Relation sync error: {e}'`, plus HTTP-body debug detail.
- Unknown action → `skipped` with `unknown action {action!r}` message.

## Approach

Split into small early-return helpers; keep `_apply_relation_change` as a thin
**dispatcher** that owns result initialization, action routing, the
unknown-action fallback, and the outer catch-all (unchanged). New helpers, all
in `sync/sync_engine.py`, placed above the dispatcher:

1. `_make_relation_result(target_name, apply_entity_id)` — result-dict factory.
2. `_has_reverse_same_type(existing_relations, target_entity_id, apply_entity_id,
   proposed_relation)` — pure predicate extracted from the inline `any(...)`.
3. `_apply_delete_relation(client, proposal, rc, apply_entity_id,
   existing_relations, rels_memo, resolve)` → result dict (the delete branch
   moved verbatim with early returns).
4. `_apply_upsert_relation(...)` → result dict: target resolution + skip,
   reverse-same-type guard, self-relation guard, `_relation_write_action`
   decision, delegation to the writer.
5. `_create_relation_change(...)` and `_update_relation_change(...)` — the two
   API-write paths, each keeping its own try/except that produces
   `_http_error_message` results (dedupes the two identical handler shapes).
6. `_apply_relation_change` (~35 lines): normalize action, route
   delete/create/update, unknown-action result, outer `try/except` catch-all.

Estimated result: dispatcher ~35, delete ~55, upsert ~65, writers ~30 each,
predicates ~20 total — same total LOC, but every function small and flat.

## Files to modify

- `kanka_wiki_updater/sync/sync_engine.py` — the only source file changed.
- `tests/test_sync/test_sync_engine_refactor.py` — add targeted direct tests
  (confirmed): `TestHasReverseSameType` truth table, `TestUnknownActionDispatch`
  (the only untested branch today), `TestRelationResultShape` factory keys.
  Existing tests stay untouched.

## Reuse

- `_relation_write_action` (`sync_engine.py:198`) — upsert decision predicate.
- `_http_error_message` (`:211`) — failed-write error message builder.
- `_record_relation_result` (`:38`) — revert-result recording.
- `rel_target` / `rel_owner` / `rel_id` / `rel_fields` (`core.entity_match`) —
  already imported in the module.
- `_apply_synopsis` (`:61`) — structural model for helper-shape results.

## Steps

- [x] 1. Add `_make_relation_result` + `_has_reverse_same_type` (pure extraction, no behavior change).
- [x] 2. Extract `_apply_delete_relation` (delete branch moved verbatim, early returns).
- [x] 3. Extract `_apply_upsert_relation` + `_create_relation_change` + `_update_relation_change`.
- [x] 4. Shrink `_apply_relation_change` to the dispatcher (routing + unknown action + outer catch).
- [x] 5. Add targeted tests in `tests/test_sync/test_sync_engine_refactor.py`: `TestHasReverseSameType` (truth table), `TestUnknownActionDispatch` (skipped result + message), `TestRelationResultShape` (factory keys).
- [x] 6. `ruff format .` + `ruff check .`; `pytest tests/test_sync/` then full `pytest` — baseline 877 passed / 17 skipped, zero new failures, zero test edits to existing assertions.
- [x] 7. GitNexus `detect_changes({scope: "compare", base_ref: "master"})` before commit — confirm only `sync_engine.py` (+ tests) affected.
- [ ] 8. On ship: move this plan to `docs/plans/archive/` (same name).

## Verification

- Full `pytest` suite green with **no changes to existing test code** (pure
  refactor — every existing assertion must pass untouched).
- `ruff check .` clean.
- `detect_changes()` shows only expected symbols in `sync/sync_engine.py`.
- Optional manual spot-check: web Sync tab → apply a proposal with relation
  changes (create + update + delete) and confirm identical UI messages.
