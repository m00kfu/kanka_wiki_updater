# M3 — Consolidate entity-name resolution into `core/entity_match.py`

## Context

Entity-name resolution is implemented in several places with divergent semantics, so the same
name can resolve at one pipeline stage and fail at another. `_rel_*` relation accessors are
duplicated verbatim (one copy carries a "keep in sync" warning comment), and
`build_entity_index` exists twice with different kinds/error-handling. Fix: one shared module
`core/entity_match.py` — all callers import from it; local copies deleted.

### Current state (verified 2026-12-13)

**Name-resolution sites:**

| # | Site | Semantics |
|---|------|-----------|
| 1 | `sync/sync_engine.py:114` `resolve_entity(client, name, entity_index_cache)` | Tiered: `_override` map (**dead — no writer exists anywhere**) → wiki-link parse (`_WIKI_LINK_RE`, :104) → exact via `name_map` → substring (≥5 chars, ordered multi-word boundary check) → `difflib.get_close_matches` cutoff 0.8. Called by `apply_proposal`'s `_resolve` closure (:766) and `_resolve_relation_entity_id` (:366). GitNexus: LOW risk, 1 direct caller. |
| 2 | `sync/synopsis_generator.py:500` `_resolve_target_name(target_name, index)` | Case-insensitive **exact only** (linear scan). Used at :749 for attitude-delta lookup. Tested in `tests/test_sync/test_attitude_helpers.py`. |
| 3 | `review/web/__init__.py:1256-1270` (regenerate route) | Inline: mentioned-first via `find_mentioned_entities`, then case-insensitive **exact only** wiki-wide scan. |
| 4 | `core/mentions.py:244` `fuzzy_name_matches` | Different domain (free-text → set of mentioned ids). **Stays as-is** — entity_match.py will document the division. |

**Superseded item from the M3 report:** `relation_conflicts._find_target_entity_id` no longer
exists — the dead module was deleted in commit `e66145c` (see
`docs/plans/archive/2026-12-13-relation-conflicts-h6.md`).

**`_rel_*` duplication (verbatim copies):** `sync/sync_engine.py:63-84` (`_rel_target`,
`_rel_owner`, `_rel_id`, `_rel_fields`; used :496-629, :832-833) ·
`sync/synopsis_generator.py:491-497` (`_rel_target` + warning comment; used :521) ·
`cli/revert.py:45-53` (`_rel_target`, `_rel_id`; used :262-280). The sync_engine.py:57-60
comment "used by both review_web.py and review.py" is **stale** — review web imports none of them.

**`build_entity_index` duplication:** `sync_engine.py:228` (characters+locations only, no error
handling) vs `synopsis_generator.py:122` (all 4 kinds, per-kind try/except, richer row shape
incl. `entity_id`, `<UNKNOWN>` name fallback). Review web uses both
(`_shared_entity_index` → sync_engine version, review/web/__init__.py:116; routes :1123/:1222 →
synopsis_generator version). `name_map` construction duplicated at sync_engine.py:245-249 and
review/web/__init__.py:117-119. `_to_dict` (synopsis_generator.py:111) supports the richer
builder and is also used at synopsis_generator.py:1070.

### Decisions (confirmed with user 2026-12-13)

1. **Two shared functions** — tiered `resolve_entity_name` for the apply path; strict
   `exact_entity_match` for attitude lookup + regenerate route. No behavior change at strict
   sites (fuzzy can't silently bind an attitude delta to the wrong entity).
2. **Unify `build_entity_index`** in this plan (superset version wins) + a `build_name_map` helper.
3. **`core/mentions.py` stays as-is** — mention detection is a different domain.

## Approach

New module `kanka_wiki_updater/core/entity_match.py` (move code, don't rewrite logic):

```python
def build_entity_index(client) -> dict      # superset from synopsis_generator.py:122 (4 kinds,
                                            #   per-kind try/except, _to_dict, <UNKNOWN> fallback)
def build_name_map(index) -> dict          # {stripped-lower name: eid}; skips nameless rows
def get_or_build_index(client, cache)      # from sync_engine._get_or_build_index (:243):
                                            #   dict → fresh build; (index, name_map) tuple → passthrough
def resolve_entity_name(client, name, entity_index_cache)  # tiered, from sync_engine.resolve_entity
                                            #   (:114) keeping its exact (client, name, cache) contract;
                                            #   dead `_override` branch dropped
def exact_entity_match(name, index)        # strict case-insensitive exact; from
                                            #   synopsis_generator._resolve_target_name (:500),
                                            #   same defensive semantics (None/empty → None)
def rel_target(rel) / rel_owner(rel) / rel_id(rel) / rel_fields(rel)   # from sync_engine.py:63-84,
                                            #   now public names
def to_dict(obj)                           # moved from synopsis_generator._to_dict (:111)
```

Notes:
- `resolve_entity_name` keeps the current `(client, name, cache)` signature — the apply path and
  review-web shared cache rely on the dict/truple contract; changing it buys nothing.
- `_to_dict` moves to core (needed by `build_entity_index`); synopsis_generator.py:1070 imports it back.
- **Behavior improvement (intended):** sync_engine's index becomes 4-kind, so relation targets of
  kind `organization`/`creature` finally resolve by name (previously `_KIND_PARAM_MAP` supported
  writing them but resolution could never find them). Cost: 2 extra throttled calls (~2.1 s each)
  per fresh index build; review web's 300 s TTL cache (`ENTITY_INDEX_CACHE_TTL`, review/web/__init__.py:96)
  amortizes this.
- MagicMock-based tests degrade gracefully: the per-kind try/except catches the TypeError from
  iterating a bare MagicMock.

## Files to modify

- **Create** `kanka_wiki_updater/core/entity_match.py`
- `kanka_wiki_updater/sync/sync_engine.py` — delete `resolve_entity`, `_rel_*` (:63-84),
  `build_entity_index` (:228), `_get_or_build_index` (:243), `_WIKI_LINK_RE` (:104), `difflib`
  import; import from core; update module docstring (:10 advertises `resolve_entity`); drop stale
  comment (:57-60).
- `kanka_wiki_updater/sync/synopsis_generator.py` — delete `_rel_target` (:491-497),
  `_resolve_target_name` (:500-514), `build_entity_index` (:122-152), `_to_dict` (:111-120);
  import `rel_target`, `exact_entity_match`, `build_entity_index`, `to_dict` from core; update
  `_get_current_attitude` (:521), attitude lookup (:749), `_to_dict` use (:1070), internal
  `build_entity_index` use (:1086).
- `kanka_wiki_updater/cli/revert.py` — delete `_rel_target`/`_rel_id` (:45-53); import `rel_target`,
  `rel_id` from core; update uses (:262-280).
- `kanka_wiki_updater/review/web/__init__.py` — `_shared_entity_index` (:107-123) uses core
  `build_entity_index` + `build_name_map`; regenerate-route exact fallback (:1263-1270) →
  `exact_entity_match` (keep mentioned-first preference); update imports (:1123, :1222).
- `kanka_wiki_updater/sync/ingest_journal.py` — import `build_entity_index` from core instead of
  synopsis_generator (:59, :79; docstring :10).
- `tests/test_sync/test_attitude_helpers.py` — import `rel_target`, `exact_entity_match` from
  `core.entity_match`; rename calls; move the accessor tests to the new test file if cleaner.
- `tests/test_sync/test_sync_pipeline.py` — import `build_entity_index` from core (:8-10); the
  MockClient there already implements all four `get_*` methods.
- **Create** `tests/test_core/test_entity_match.py`
- `AGENTS.md` — add `entity_match.py` to the package tree and module table.

## Reuse

- Tiered logic: `sync/sync_engine.py:114-216` + `_WIKI_LINK_RE` (:104) + `_get_or_build_index` (:243) — moved verbatim.
- Accessors: `sync/sync_engine.py:63-84` (most complete set of 4).
- Builder: `sync/synopsis_generator.py:122-152` (superset) + `_to_dict` (:111).
- Strict matcher: `sync/synopsis_generator.py:500-514`.
- `core/mentions.py` wiki-link/mention helpers stay where they are (text-level domain).

## Steps

- [x] 1. Create `core/entity_match.py` with the API above (moves, no logic rewrites; drop dead
      `_override` branch; public accessor names).
- [x] 2. Create `tests/test_core/test_entity_match.py`: tiered resolution (wiki link → exact →
      substring incl. multi-word boundary + <5-char guard → difflib 0.8 → None), cache dict-vs-tuple
      handling, `exact_entity_match` (case/whitespace/empty/None-name/not-found), `build_name_map`,
      `build_entity_index` (4 kinds via fake client; per-kind exception → continue), `rel_*`
      accessors (dict + object forms).
- [x] 3. Update `sync_engine.py`: import from core, delete local copies, fix docstring/comment.
- [x] 4. Update `synopsis_generator.py`: delete copies, import from core, update the four use sites.
- [x] 5. Update `cli/revert.py`: import accessors from core.
- [x] 6. Update `review/web/__init__.py`: shared index + regenerate route.
- [x] 7. Update `ingest_journal.py` import.
- [x] 8. Update `tests/test_sync/test_attitude_helpers.py` and `tests/test_sync/test_sync_pipeline.py` imports.
- [x] 9. `AGENTS.md` tree + module table row.
- [x] 10. `ruff check . --fix && ruff format . && pytest` green; GitNexus `detect_changes()`
      (repo `kanka_wiki_updater`) before commit to confirm only expected symbols/flows affected.

## Verification

- `pytest` — full suite; watch `test_attitude_helpers.py`, `test_sync_pipeline.py`
  (build_entity_index tests), `test_sync_engine_refactor.py` (`_resolve_relation_entity_id`
  untouched), `test_review_web.py`, `test_core/test_mentions.py`.
- `ruff check .` clean, `ruff format .` applied.
- `grep -rn "def _rel_target\|def _rel_id\|def build_entity_index\|def _resolve_target_name" kanka_wiki_updater/`
  → only `core/entity_match.py`.
- GitNexus `detect_changes({scope: "compare", base_ref: "master"})` — affected symbols limited to
  the moved/renamed ones.
- Manual smoke: (a) review web Sync tab — apply a relation proposal whose target name differs in
  case from the wiki name; (b) apply a proposal targeting an **organization** by name (newly
  resolvable); (c) `kanka-wiki-updater revert` still finds/undoes a relation batch.