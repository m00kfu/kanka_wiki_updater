# Audit P2 Follow-up — regen index cache, entity-match fold, import hygiene (items 5–9)

Remaining open items from `.docs/maintainability-audit-2026-12-15.md` §2 (P2 — sync),
after the quick-win cluster (commit `45efa27`) already closed items 3, 4, 10, 11, 18.

Baseline: `ruff check` clean · targeted pytest subset 212 passed (verified 2026-12-15).

---

## Context

The 12-15 audit's §2 sync list (items 3–9) was handed over as the work queue.
Verification against current HEAD shows **items 3 and 4 are already fixed** — the
audit snapshot predates the quick-win cluster commit:

- **Item 3 (M2 reverse-relation fallthrough)** — FIXED in `45efa27`.
  `kanka_wiki_updater/sync/sync_engine.py:450-470` now appends the note and,
  when no forward relation exists, returns `status='noop'` with an explanatory
  message instead of falling through to `create_relation` (409). When a forward
  relation *does* exist it still falls through to a legitimate update — covered
  by `tests/test_sync/test_sync_engine_refactor.py::test_create_skipped_with_noop_when_reverse_same_type_exists`
  and `::test_update_still_applies_when_reverse_same_type_exists`.
- **Item 4 (S-N3 regen known-names)** — FIXED in `45efa27`.
  `kanka_wiki_updater/sync/synopsis_generator.py:1081-1084` (`_regenerate_new_entity`)
  now uses `build_entity_index(client)` (all four kinds, failures reported not
  swallowed) — covered by `tests/test_sync/test_regen_new_entity_known_names.py`.

**No code changes for items 3–4**; this plan covers items 5–9 only.

---

## Approach

### Item 5 — route regeneration through the TTL-cached entity index

Three regen functions each rebuild the full index (paginated, throttled
~2.1 s/request per kind-list) on every call, while the web apply path already
uses the TTL-cached `_shared_entity_index` (`review/web/entity_index.py:28`,
used at `routes_review.py:61`):

| Function | Location | Build site |
|---|---|---|
| `regenerate_skipped_entity` | `sync/synopsis_generator.py:937` | `:1017` |
| `_regenerate_new_entity` | `sync/synopsis_generator.py:1066` | `:1083` |
| `_regenerate_update` | `sync/synopsis_generator.py:1145` | `:1180` |

`regenerate_proposal` (`:863`) dispatches to the latter two; both are reached
from `routes_review.py:219` (regenerate route) and `routes_sync.py:182`
(retry-skipped route).

**Fix — optional `index=None` parameter, threaded through:**

1. Add `index=None` to `regenerate_proposal`, `_regenerate_new_entity`,
   `_regenerate_update`, and `regenerate_skipped_entity`. Each falls back to
   `build_entity_index(client)` when `index is None` (existing per-function
   error handling stays exactly as-is — backward compatible for all current
   callers/tests).
2. `routes_review.regenerate_proposal_route`: fetch the shared index under
   `_sync_lock` before calling the generator:
   ```python
   try:
       with _sync_lock:
           index_cache = _shared_entity_index(client)
   except Exception as e:
       return jsonify({'error': f'Cannot build entity index: {e}'}), 502
   ```
   then pass `index=index_cache[0]`. (`_shared_entity_index` is already
   imported at `routes_review.py:12`.)
3. `routes_sync` retry-skipped route: same pattern — add the
   `_shared_entity_index` import from `review.web.entity_index`, fetch under
   `_sync_lock`, pass `index=`. Keep its existing function-local
   `regenerate_skipped_entity` import (out of scope).
4. The lock is held only for the cache fetch/rebuild, never across the LLM
   call — consistent with the cache's documented contract ("all access
   happens under `deps._sync_lock`").

Chosen over moving the cache into `core/`: no new global state in core,
explicit data flow, and the cache's insert-on-create mutation stays owned by
the web layer.

### Item 6 — fold `_is_known_entity` into `core/entity_match.py`

`_is_known_entity` (`synopsis_generator.py:804-856`) + its thresholds
`KNOWN_NAME_SHORT_THRESHOLD`/`KNOWN_NAME_FUZZY_RATIO` (`:76-77`) are a fuzzy
entity-name matcher living in the prompt module, imported cross-module by
`ingest_journal.py:57` and called at `ingest_journal.py:147`. It is name-matching
logic — `core/entity_match.py` is the codebase's single home for that.

**Fix:**

1. Move the function to `core/entity_match.py` as public `is_known_entity`
   (constants move with it, same names). Docstring stays; note it's the
   dedup-filter matcher (substring both directions + first-word fuzzy +
   accent-insensitive), distinct from `resolve_entity_name` (resolution) and
   `exact_entity_match` (strict lookup).
2. `synopsis_generator.py`: delete the function + constants; drop the now-unused
   `difflib` (`:25`) and `unicodedata` (`:28`) imports (verified: only used by
   this function).
3. `ingest_journal.py`: remove `_is_known_entity` from the
   `synopsis_generator` import block (`:55-61`); add `is_known_entity` to the
   existing `core.entity_match` import (`:36`); update the call at `:147`.
4. No back-compat re-export — the only importers are `ingest_journal.py` and
   `tests/test_sync/test_sync_pipeline.py:9` (updated in the same pass).

### Item 7 — remove stale F401 suppression + unused imports in `sync_engine.py`

`ruff check --select F401` with per-file-ignores disabled finds **three** unused
imports masked by the `pyproject.toml:36` ignore (the audit named only the
first): `pkg_config` (`:21`), `KankaClient` (`:31`), `APPLY_RESULT_KEYS`
(`:32`). Verified: no test patches these names on `sync_engine` (tests patch
`review.web.deps.KankaClient` and import functions directly); the comment at
`:19-20` ("so tests can mock them at module level") is stale.

**Fix:** delete the three unused imports (keep `KankaError`, `endpoint_for_kind`,
`Proposal`, `validate_proposal` — all used), delete the stale comment, remove
the `"kanka_wiki_updater/sync/sync_engine.py" = ["F401"]` per-file-ignore from
`pyproject.toml`. `APPLY_RESULT_KEYS` consumers import it from
`sync.proposals` directly (`routes_review.py:14`) — unaffected.

### Item 8 — hoist lazy imports whose circularity is gone

Verified import graphs:

- `sync_orchestrator.py:131` — `sync_events.ENTITY_STATUSES`: `sync_events.py`
  imports stdlib only → **no cycle, hoist** to module level, drop comment.
- `synopsis_generator.py:475` (`_generate_reciprocals`) —
  `relation_types.get_inverse_label`: `relation_types` imports only
  `core.relation_vocabulary` + `sync.proposals` (which import core + stdlib) →
  **no cycle, hoist** to module level, drop comment.
- `synopsis_generator.py:976-978` (`regenerate_skipped_entity`):
  - `relation_types.RelationTypeTracker` — same graph as above → **hoist**.
    (`ingest_journal.py:51` already imports `relation_types` at module level,
    proving no cycle.)
  - `ingest_journal.find_mentioned_entities` — **still genuinely circular**:
    `ingest_journal.py:55-61` imports `synopsis_generator` at module level.
    **Keep lazy**, rewrite the comment to say exactly that (one import, not
    two, is the circular one). Moving `find_mentioned_entities` to core would
    break its public re-export contract — out of scope.

### Item 9 — three minor fixes

**9a. `get_entity_progress` returns a live mutable dict**
(`sync_orchestrator.py:107-115`). External callers (`review/web/sse.py:125`,
`review/web/sync_jobs.py:103`) only read; the internal mutator
`set_entity_status` (`:136`) needs the live dict.

Fix: `get_entity_progress` returns `dict(job['progress'])` (shallow copy)
under the lock; add a private `_live_progress(job)` helper (creates the dict
if needed, no copy) used by `set_entity_status`.

**9b. `RelationTypeTracker.is_known` is an O(n) scan**
(`sync/relation_types.py:138-143`; `known_types` is a `label -> count` dict
mutated in `load()` `:107`, `add_type` `:182`, `ensure_seeded` `:192+`).

Fix: maintain a derived `self._known_lower: set[str]` via a small
`_rebuild_known_lower()` helper called from `__init__`, `load`, `add_type`,
and `ensure_seeded`; `is_known` becomes a set membership test. Keep the
empty/None guard (tests pass `None`).

**9c. `_default_callbacks` test-only alias** (`ingest_journal.py:73`; only
consumer is `tests/test_sync/test_ingest_callbacks.py`, ~10 import sites plus
the identity test at `:852-858`).

Fix: update the test file to import `default_callbacks` from
`kanka_wiki_updater.sync.sync_events`; delete the alias + back-compat comment
from `ingest_journal.py:70-73`; delete the now-meaningless identity test.

---

## Files to modify

| File | Items |
|---|---|
| `kanka_wiki_updater/sync/synopsis_generator.py` | 5 (index params), 6 (remove matcher), 8 (hoists) |
| `kanka_wiki_updater/review/web/routes_review.py` | 5 (pass shared index) |
| `kanka_wiki_updater/review/web/routes_sync.py` | 5 (pass shared index) |
| `kanka_wiki_updater/core/entity_match.py` | 6 (receive `is_known_entity` + constants) |
| `kanka_wiki_updater/sync/ingest_journal.py` | 6 (import/call site), 9c (remove alias) |
| `kanka_wiki_updater/sync/sync_engine.py` | 7 (remove 3 unused imports + stale comment) |
| `pyproject.toml` | 7 (remove F401 per-file-ignore) |
| `kanka_wiki_updater/sync/sync_orchestrator.py` | 8 (hoist ENTITY_STATUSES), 9a (copy semantics) |
| `kanka_wiki_updater/sync/relation_types.py` | 9b (derived lowercase set) |
| `tests/test_sync/test_sync_pipeline.py` | 6 (import/call renames) |
| `tests/test_sync/test_ingest_callbacks.py` | 9c (import from sync_events; drop identity test) |
| `tests/test_sync/test_regen_new_entity_known_names.py` (+ regen/skipped tests) | 5 (new coverage) |

## Reuse

- `review/web/entity_index._shared_entity_index` (`entity_index.py:28`) — TTL
  cache fetch, already used by the apply path; returns `(index, name_map)`.
- `core/entity_match.build_entity_index` (`entity_match.py:85`) — stays as the
  `index=None` fallback.
- `sync/sync_events.default_callbacks` — the contract home the alias pointed at.

## Steps

- [x] 0. Impact analysis (gitnexus, per AGENTS.md): `impact` upstream on
      `regenerate_proposal`, `_regenerate_update`, `_regenerate_new_entity`,
      `regenerate_skipped_entity`, `get_entity_progress`, `is_known`,
      `_is_known_entity`; report blast radius; abort/re-scope on HIGH/CRITICAL.
- [x] 1. Item 6: move `_is_known_entity` + thresholds → `core/entity_match.py`
      as `is_known_entity`; update `synopsis_generator.py`, `ingest_journal.py`,
      `tests/test_sync/test_sync_pipeline.py`.
- [x] 2. Item 5: add `index=None` to the four regen functions; wire
      `routes_review.py` + `routes_sync.py` to fetch `_shared_entity_index`
      under `_sync_lock` and pass it; add tests (passed index ⇒ no
      `client.get_characters`/etc. calls).
- [x] 3. Item 7: remove the three unused imports + stale comment from
      `sync_engine.py`; drop the per-file F401 ignore from `pyproject.toml`.
- [x] 4. Item 8: hoist `ENTITY_STATUSES` (orchestrator) and
      `get_inverse_label`/`RelationTypeTracker` (synopsis_generator); keep the
      `find_mentioned_entities` import lazy with a corrected comment.
- [x] 5. Item 9: progress copy semantics (9a), `is_known` set (9b), alias
      removal + test updates (9c).
- [x] 6. `ruff check . --fix && ruff format .`; run `detect_changes()`
      (gitnexus) before committing; confirm affected symbol set matches items
      5–9.

## Verification

```bash
ruff check . && ruff format --check .
pytest -q        # full suite; baseline 877+ passed / 17 skipped per audit,
                 # targeted subset (212 tests) verified green before starting
```

- New tests: regen with `index=` skips kind-list fetches; `is_known` still
  passes `tests/test_sync/test_relation_types.py` (incl. `None`/empty cases);
  orchestrator progress tests still pass with copy semantics.
- Manual: start the web UI (`python -m kanka_wiki_updater.review.web`), hit
  regenerate on a truncated proposal twice in a row — the second call must log
  no `built shared entity index` line (cache hit) and return faster.

## Out of scope

- Audit items 3–4 (verified shipped in `45efa27` — evidence above).
- Audit items 12–21 (review/cli/frontend/tests) — separate passes.
- Moving `find_mentioned_entities` to core (breaks its re-export contract).
- The `routes_sync.py:179` lazy import of `regenerate_skipped_entity` (not in
  the audit's item-8 list; pattern-consistent with its neighbours).