# `/api/entities` datalist cache (UI audit item 16 / M21)

## Context

Audit item 16 (`.docs/ui-audit-2026-12-17.md:576`) bundles two findings:

1. **M21 — `/api/entities` does 4× paginated, throttled Kanka fetches per page load, uncached.**
   `routes_meta.py:17-29` loops character/location/organization/creature through
   `client.fetch_by_kind` — each a full pagination pass behind the process-wide token
   bucket (~2.1 s/request). For a large campaign that is tens of seconds of background
   traffic on **every** reload, competing with a running sync for the same rate-limit
   bucket. `loadEntities()` fires from `initApp` (`main.js:444`) and again after
   sync finalize/retry (`sync-stream.js:359, 527`) and after new-entity approvals
   (`actions.js:128, 287`) — so the uncached fetch hits on every one of those triggers.
2. **M17 — page-load reattach to a running job.** **Already shipped** (commit `5916b42`,
   audit item 12): `reattachIfSyncRunning()` (`sync.js:736`) is called from `initApp`
   (`main.js:445`), and the 5 s tick (`main.js:451-456`) drives `updateSyncIndicator()`
   (`ui.js:160`). **No work remains for M17** — the audit doc line is stale on this point.

This plan implements the M21 cache only.

## Approach

Add a dedicated TTL cache for the datalist entity list, **homed in
`review/web/entity_index.py`** (the module that already owns process-wide entity-cache
state), mirroring the `_shared_entity_index` TTL pattern:

- `_entities_list(client)` builds `[{'id': row['id'], 'name': row['name']}, ...]` via the
  existing per-kind `fetch_by_kind` loop (moved verbatim from `routes_meta.py`, including
  its per-kind skip warning — payload shape and warning text unchanged), caching
  `(list, built_at)` with `time.monotonic()`; rebuild only when missing or older than
  `ENTITY_INDEX_CACHE_TTL` (300 s — same data domain, one knob).
- `_invalidate_entity_index()` (the revert hook, `routes_revert.py:77`) clears **both**
  caches → reverted entities drop from autocomplete for free.
- `_register_created_entity()` (insert-on-create, called from the apply path at
  `routes_review.py:89-90`) also appends the new entity to the list cache **when warm**,
  preserving the shipped M22 behavior (new entity immediately offered in autocomplete
  after approval) without forcing a rebuild. Guard against double-insert: the apply
  route re-registers on retry (`sync_engine.py:90-100` REUSE branch), so skip when an
  entry with the same `id` is already present.
- `routes_meta.get_entities` becomes a thin wrapper: `make_client()` → `_entities_list(client)`.
- **No `_sync_lock` around the list build**: it is an independent global; a concurrent
  cold build (e.g. page load racing an approval refresh) is benign — the token bucket
  paces both passes and last-write-wins. Holding `_sync_lock` would instead block all
  apply/revert paths during a cold page-load build. Document this in the docstring.
- **Frontend: no changes.** `loadEntities()` stays fire-and-forget; the server cache
  makes repeated calls free.

Rejected alternative: serving from `_shared_entity_index` directly — it would change the
payload id semantics (index keyed by `entity_id`, entries carry `local_id`), regress the
audit-item-15 logging hygiene (`build_entity_index` prints per-kind errors to **stderr**,
`entity_match.py:100`), require a test rewrite, and hold `_sync_lock` across a cold
paginated build on every page load.

## Files to modify

- `kanka_wiki_updater/review/web/entity_index.py`
  - add `import logging`, module `logger = logging.getLogger(__name__)`
  - add `_entities_list_cache = None  # ([{'id','name'}], built_at) or None`
  - add `_entities_list(client)` (build loop moved from routes_meta, TTL check, logging)
  - extend `_invalidate_entity_index()` to clear `_entities_list_cache` too
  - extend `_register_created_entity()` to append into the warm list cache (dedupe by id)
- `kanka_wiki_updater/review/web/routes_meta.py`
  - `get_entities()` → thin wrapper over `_entities_list`; drop now-unused imports
    (`make_client` stays — the wrapper still builds a client)
- `tests/test_review/test_review_web.py`
  - `TestApiEntitiesSkipLogging` (line ~3103): call `ei._invalidate_entity_index()` at
    test start (module-global cache now persists across tests); repoint the `caplog`
    logger from `...web.routes_meta` to `...web.entity_index` (the skip warning moves
    with the build loop). Message text unchanged.
- `tests/test_review/test_entity_index_cache.py`
  - new `TestEntitiesListCache` class:
    - repeated `/api/entities` GETs → `fetch_by_kind` called exactly once (one pass per kind)
    - `_invalidate_entity_index()` clears the list cache (next GET rebuilds)
    - `_register_created_entity()` insertion appears in a subsequent GET with no rebuild
    - simulated TTL expiry (`built_at` set > 300 s in the past) forces a rebuild
    - double-registration does not duplicate the entry

## Reuse

- TTL-cache pattern: `entity_index.py:18-42` (`ENTITY_INDEX_CACHE_TTL`, `time.monotonic()`,
  tuple `(data, built_at)` cache slot).
- Invalidation hook: `_invalidate_entity_index()` — already called by the journal-revert
  path (`routes_revert.py:77`).
- Insert-on-create: `_register_created_entity()` (`entity_index.py:45-74`) — already
  called by the apply path (`routes_review.py:89-90`); `proposal['created_local_id']`
  (`sync_engine.py:124`) is the same id space as list rows' `id`.
- Per-kind skip loop + warning text: `routes_meta.py:17-29` (moved, not rewritten).
- Test reset pattern: `test_entity_index_cache.py:20-22` (`ei._invalidate_entity_index()`
  at test start).

## Steps

- [x] 1. GitNexus impact check on the symbols being touched (`get_entities`,
  `_invalidate_entity_index`, `_register_created_entity`, upstream direction) per AGENTS.md.
- [x] 2. `entity_index.py`: add logger, `_entities_list_cache`, `_entities_list(client)`
  (move the per-kind loop from routes_meta verbatim, incl. warning text); extend
  `_invalidate_entity_index()`; extend `_register_created_entity()` with the warm-cache
  insert + dedupe guard.
- [x] 3. `routes_meta.py`: `get_entities()` → thin wrapper; clean unused imports.
- [x] 4. Update `TestApiEntitiesSkipLogging` (cache reset + logger repoint).
- [x] 5. Add `TestEntitiesListCache` tests (five cases listed above).
- [x] 6. `ruff check . --fix && ruff format .`; run `pytest tests/test_review/` then full
  `pytest`.
- [ ] 7. `node .gitnexus/run.cjs analyze` after commit (AGENTS.md convention).

## Verification

- `pytest tests/test_review/test_entity_index_cache.py tests/test_review/test_review_web.py -v`
  then full `pytest`; `ruff check .` clean.
- Manual (requires `.env` + Kanka token): start `python -m kanka_wiki_updater.review.web`,
  load the page twice — second load serves `/api/entities` from cache (no Kanka request
  traffic; observable via stderr debug lines / absence of paced requests). Approve a
  `new_entity` proposal → its name appears in the relation-target datalist immediately
  (insert-on-create). Revert that journal → next `loadEntities()` rebuilds without the
  deleted entity. During a running sync, reload the page → M17 reattach still works
  (regression spot-check).
