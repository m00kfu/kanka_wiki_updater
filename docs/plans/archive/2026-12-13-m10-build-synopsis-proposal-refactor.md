# M10 — `build_synopsis_proposal`: extract named steps, kill the duplicated block

Audit item: `.docs/maintainability-audit-2026-12-12.md` §2 M10 (line 181). Part of the M-series refactor campaign (M1, M3, M9 shipped; see `docs/plans/archive/2026-12-13-m9-orchestrator-job-lifecycle.md` for the house style).

## Context

`build_synopsis_proposal` (`kanka_wiki_updater/sync/synopsis_generator.py:536-745`, ~210 lines) does eight things inline: builds prompts, makes two LLM calls with error handling, runs four normalization passes, detects info loss, validates relation types, computes attitudes, generates reciprocals, and re-enriches reciprocals. Three concrete defects:

1. **Duplicated `_type_status` block** — the `is_known`/`suggest_similar` annotation appears twice nearly verbatim: once for validated originals (~`:663-679`) and once for reciprocals (~`:706-718`, guarded by `if '_type_status' not in rc`).
2. **In-place mutation + recomputation** — `synopsis_result` is mutated (`synopsis_result['truncated'] = ...`, `synopsis_result['_info_loss_warning'] = True`, ~`:648-655`), then `truncated` and `_info_loss_warning` are *recomputed* from the same inputs in the return dict (~`:735-738`). Two sources of truth for one flag; the mutation has no external consumer (`synopsis_result` never leaves the function).
3. **Untestable steps** — relation validation, attitude-delta application, and info-loss detection can only be exercised through `build_synopsis_proposal` with `chat_json` mocked.

Intended outcome: main function reads as a pipeline of named steps; each extracted step is directly unit-testable without mocking `chat_json`; `truncated`/`_info_loss_warning` computed exactly once.

**Public contract is preserved byte-for-byte**: same signature, same return dict keys (`truncated`, `_info_loss_warning`, `_llm_error`, `relation_changes` with `_type_status`/`similar_types`/attitude fields), same `None`-on-no-change behavior, same stderr messages, same early-return ordering (no-change check happens after text normalization, before relation processing).

## Impact analysis (GitNexus, run 2026-12-13)

`impact({target: "build_synopsis_proposal", direction: "upstream"})` → **CRITICAL**, 7 impacted (3 direct callers, 6 execution flows, 5 modules):

- **Direct callers**: `propose_update` (`synopsis_generator.py:752`), `_regenerate_update` (`synopsis_generator.py:989`), web `regenerate_entity` (`review/web/__init__.py:1138-1191`).
- **Flows**: ingest (`_process_journal` → `propose_update`), regenerate (web → `regenerate_proposal` → `_regenerate_update`), retry thread, `run_ingest`/`main`.

Risk is HIGH-by-graph but LOW-by-design: this is an internal extraction that changes no signature and no output shape. Mitigation = contract-preservation rule above + full existing test suite green (no test edits expected — see Files).

## Approach

Pure internal refactor of `kanka_wiki_updater/sync/synopsis_generator.py`. No caller changes, no behavior changes.

### New module-level helpers (all private, directly importable by tests)

1. **`_annotate_type_status(rc: dict, tracker: RelationTypeTracker | None) -> dict`**
   Returns a *copy* of `rc` with `_type_status` + `similar_types` filled:
   - `tracker is None` → `{'_type_status': 'unknown', 'similar_types': []}` (via `setdefault`, so already-annotated entries pass through).
   - known/empty label → `'known'`, `[]`; unknown label → `'new_suggested'` + `tracker.suggest_similar(label)`.
   - Uses `setdefault` semantics for `_type_status`, which reproduces both existing call sites: the originals loop operates on fresh `dict(rc)` copies from raw LLM output (never pre-annotated → unconditional set is equivalent), and the reciprocal pass needs the `if '_type_status' not in rc` skip. Note: `RelationTypeTracker.enrich_proposals` (`sync/relation_types.py:375`) contains the same proposal-level logic for `load_queue` enrichment — leave it alone (different granularity: proposals vs. single rc), but add a one-line cross-reference comment.

2. **`_apply_attitude_deltas(relation_changes: list[dict], entity: dict, index: dict) -> None`**
   Moves the `for rc in validated_rels` loop verbatim (~`:682-704`): for `create`/`update` actions, pops the transient `attitude_delta`, resolves `target_name` via `exact_entity_match`, reads current score via `_get_current_attitude`, sets `rc['attitude'] = compute_new_attitude(current_score, delta)`. Mutates in place (matches current behavior; document it).

3. **`_detect_info_loss(proposed_text: str, entity: dict) -> tuple[str, bool]`**
   Returns `(previous_text, is_potentially_truncated)`. Contains: citation-strip fallback (`JOURNAL_LINK_RE.sub`), the 0.65 threshold constant (named `INFO_LOSS_THRESHOLD` at module level or kept as a local — keep local `0.65` value identical), and the strip-then-raw fallback for `previous_text`. The no-change early return (`normalize_text` comparison + force-regen stderr diagnostic) stays in the main function — it's control flow, not a step.

4. **`_validate_relation_changes(raw_rels: list[dict], tracker) -> list[dict]`**
   The whole relations sub-pipeline: per-rc `_annotate_type_status` → `_apply_attitude_deltas` → `_generate_reciprocals` → `_annotate_type_status` again for reciprocals. Returns the final list. This is where defect #1 dies (one annotation helper, two call sites inside).

### Main function becomes a readable pipeline

```
known_types_list → _build_prompts → (None if no prompt)
→ Call 1: synopsis (LLMError/Exception → {'_llm_error': str(e)})   [unchanged]
→ Call 2: relations if config.GENERATE_RELATIONS (failure → {})     [unchanged]
→ four normalization passes (_normalize_proposed → _deduplicate_journal_tags
  → _inject_journal_italics → _ensure_trailing_space_after_journal_tags)  [unchanged]
→ _detect_info_loss → no-change early return (force diagnostic kept)      [unchanged]
→ truncated = synopsis_result.get('truncated', False) or '[TRUNCATED:' in change_summary   [computed ONCE]
→ info_loss_warning = is_potentially_truncated and not truncated          [computed ONCE]
→ _validate_relation_changes(...) (or [] when GENERATE_RELATIONS is off)
→ return proposal dict using the single truncated/info_loss_warning values
```

**Mutation removal**: delete the `synopsis_result['truncated'] = ...` and `synopsis_result['_info_loss_warning'] = True` writes; the return dict already recomputes identical values, so behavior is unchanged and there is now one source of truth. (`synopsis_result` is a local from `chat_json`; nothing reads the mutated fields — verified: no other module inspects it.)

The two LLM calls stay inline in the main function — their error handling is entangled with early returns (`{'_llm_error': ...}` aborts the proposal; relations failure degrades to `{}`), and extracting them would just move try/except around, not reduce responsibility.

## Files to modify

- `kanka_wiki_updater/sync/synopsis_generator.py` — the only production file. Helpers added near the existing relation helpers (`_get_current_attitude` / `_generate_reciprocals` / `compute_new_attitude`, `:454-534`); `build_synopsis_proposal` rewritten as the pipeline above.

No test file edits expected — existing tests exercise the public contract only:
- `tests/test_sync/test_relation_parsing.py` — `_type_status` outcomes via `build_synopsis_proposal` (must stay green untouched).
- `tests/test_sync/test_sync_pipeline.py:428-547` — `truncated` / info-loss flag tests.
- `tests/test_sync/test_attitude_helpers.py`, `tests/test_sync/test_relation_reciprocals.py` — helpers unchanged.
- `tests/test_review/test_review_web.py` — mocks `build_synopsis_proposal` wholesale; unaffected.

## Reuse

- `_annotate_type_status` reproduces the exact branch logic already in the two inline blocks and in `RelationTypeTracker.enrich_proposals` (`sync/relation_types.py:375-402`) — same three outcomes (`known` / `new_suggested` / `unknown`), same empty-label → `known` rule.
- `_apply_attitude_deltas` reuses existing `exact_entity_match` (already imported), `_get_current_attitude` (`:454`), `compute_new_attitude` (`:513`).
- `_detect_info_loss` reuses `JOURNAL_LINK_RE` (already imported) and the existing strip logic.
- `_validate_relation_changes` reuses `_generate_reciprocals` (`:465`) unchanged.

## Steps

- [x] 0. Re-run GitNexus `impact` (upstream) on `build_synopsis_proposal` to confirm the blast radius above is still current; report it. (Already run 2026-12-13: CRITICAL / 7 impacted / 3 direct callers — contained because the public contract is unchanged.)
- [x] 1. Add `_annotate_type_status`, `_detect_info_loss`, `_apply_attitude_deltas`, `_validate_relation_changes` to `synopsis_generator.py` (logic moved verbatim, no behavior deltas).
- [x] 2. Rewrite `build_synopsis_proposal` body as the named-step pipeline; delete the duplicated annotation block and the `synopsis_result` mutations; compute `truncated` / `_info_loss_warning` once.
- [x] 3. New unit tests (no `chat_json` mocking) — new file `tests/test_sync/test_synopsis_generator_steps.py`:
  - `_annotate_type_status`: known label → `known`/`[]`; unknown → `new_suggested` + suggestions; empty label → `known`; `tracker=None` → `unknown`; pre-annotated rc passes through unchanged (setdefault semantics).
  - `_detect_info_loss`: short output flagged; citation-stripped previous text used; strip-empty falls back to raw; threshold boundary at 0.65.
  - `_apply_attitude_deltas`: create with unresolvable target (baseline 0); update with resolvable target (current score + delta, clamped); delete action skipped; missing `attitude_delta` leaves attitude unset (backward compat); `attitude_delta` popped from output.
  - `_validate_relation_changes`: originals annotated, reciprocals generated *and* annotated, reciprocal of asymmetric type gets inverse-label annotation, no double-annotation of originals.
- [x] 4. `ruff check . --fix && ruff format .`; full `pytest`; `detect_changes()` (GitNexus) before commit — expect only `build_synopsis_proposal` + new symbols in scope.

## Verification

- `pytest tests/test_sync/ tests/test_review/ -q` green — especially `test_relation_parsing.py`, `test_sync_pipeline.py` truncation tests, `test_relation_reciprocals.py`, `test_attitude_helpers.py` **unmodified**.
- `pytest` (full suite) green; `ruff check .` clean.
- Manual spot-check: `python -m kanka_wiki_updater.review.web`, regenerate one entity from the Sync/New tab, confirm proposal diff, `_info_loss_warning` display, and relation `_type_status` badges render as before.
- Grep sanity: `'[TRUNCATED:'` appears exactly once in `synopsis_generator.py`; no `synopsis_result['` writes remain.
