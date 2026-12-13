# Speed up batch approve

## Context

Batch-approving a journal's proposals is dominated by redundant Kanka API calls, each
paced at ~2.1 s (`KANKA_REQUEST_INTERVAL`). Measured cost per proposal, via
`update_status` → `apply_proposal(client, proposal, {})`:

- **Entity index rebuilt from scratch for every proposal** (`review/web/__init__.py:262`
  and `:371` pass `{}` → `_get_or_build_index` → `build_entity_index` =
  `get_characters()` + `get_locations()`, both paginated ≈ 3–4 requests ≈ 7 s).
  The index barely changes within a batch — this is ~50–60% of batch-approve time.
- **`get_relations` re-fetched per relation change** (`sync/sync_engine.py` relation
  loop): R relation changes on the same owner = R identical `get_relations` calls.
- Newly created entities are only resolvable as relation targets for later proposals
  *because* each proposal rebuilds the index (the `override_map` writes inside
  `apply_proposal` are dead code — written, never read; `resolve_entity` reads
  `entity_index_cache['_override']`, which nobody sets).

Typical 8-proposal journal: ~130 requests ≈ 4.5 min. Target: ~45 requests ≈ 1.5 min.

What will NOT help: lowering the interval (already at the ~30 req/min budget edge),
parallel requests (budget is req/min, and the throttle serializes), front-end queue
re-fetches (cheap SQLite reads).

## Approach

Decided with user: scope = cache + memoization only (server-side batch endpoint
is a possible later plan); cache = 5-min TTL + immediate invalidation on revert.

1. **Shared entity-index cache in the web layer** (biggest win).
   - Module-level `_entity_index_cache` in `review/web/__init__.py` holding
     `(index, name_map, built_at)` or `None`; all access under `_sync_lock`
     (already held by every apply/revert path).
   - Helper `_shared_entity_index(client)`: build if missing or older than
     `ENTITY_INDEX_CACHE_TTL` (300 s), else reuse. Returns the `(index, name_map)`
     tuple — `apply_proposal`/`_get_or_build_index` already accept that form.
   - `update_status` (:262) and `sync_proposal` (:371) pass the shared tuple
     instead of `{}`.
   - After a successful new-entity creation (proposal has `created_entity_id`),
     insert the entity into the shared cache (`index[eid]` + `name_map[name]`) so
     later proposals resolve it as a relation target — preserving the documented
     "entity creation during review" gotcha without a rebuild.
   - Invalidate (set `None`) in `revert_journal_route` (:445) so reverted/deleted
     entities stop resolving. TTL bounds staleness for out-of-process changes
     (CLI revert, manual Kanka edits): an entity created in Kanka within the TTL
     window won't resolve → relation skipped with a warning (non-fatal), retry
     works after expiry.
2. **Memoize `get_relations` per owner within one `apply_proposal` call**
   (`sync/sync_engine.py`): local dict keyed by `apply_entity_id`; pop the entry
   after any successful create/update/delete on that owner so subsequent relation
   changes see fresh state (delete lookup + reverse-direction detection stay correct).
3. **Remove the dead `override_map` writes** in `apply_proposal` + fix the
   `_resolve` docstring (behavior-neutral; the shared-cache insert above is the
   real mechanism). Keep `resolve_entity`'s `_override` check (harmless).

## Files to modify

- `kanka_wiki_updater/review/web/__init__.py` — shared cache + helper, pass tuple
  at :262/:371, insert-on-create, invalidate on revert.
- `kanka_wiki_updater/sync/sync_engine.py` — `get_relations` memoization +
  invalidation; dead `override_map` cleanup.
- `tests/test_review/test_review_web.py`, `tests/test_sync/` — new tests (below).

## Reuse

- `sync_engine._get_or_build_index` already accepts a `(index, name_map)` tuple
  cache — no signature changes needed.
- `_sync_lock` (`review/web/__init__.py:87`) already serializes all apply/revert
  paths — the cache needs no extra locking.
- Existing test harness: `app_with_queue` fixture in
  `tests/test_review/test_review_web.py`; `tests/test_sync/` mocks KankaClient.

## Steps

- [x] 1. Add `_entity_index_cache` + `_shared_entity_index(client)` + TTL constant
  to `review/web/__init__.py`; invalidate helper `_invalidate_entity_index()`.
- [x] 2. `update_status` + `sync_proposal`: use shared cache; insert created
  entities into it after successful `new_entity` applies.
- [x] 3. Invalidate cache in `revert_journal_route`.
- [x] 4. Memoize `get_relations` per owner in `apply_proposal` with mutation
  invalidation; remove dead `override_map` writes + fix `_resolve` docstring.
- [x] 5. Tests: shared index built once across two approvals; created entity
  resolvable by a later proposal without rebuild; revert invalidates; same-owner
  rc's trigger one `get_relations`; mutation invalidates memo.
- [x] 6. `ruff check .` + full `pytest`; manual batch-approve timing check in the
  web UI (compare request volume / wall time).
- [ ] 7. Commit; `detect_changes()` before committing (AGENTS.md).

## Verification

- `pytest` green (currently 639 passed, 17 skipped) + new tests.
- Manual: batch-approve an 6–10 proposal journal; confirm visibly faster and no
  429 bursts; approve a new-entity proposal followed by an update referencing it
  as relation target (target resolves from shared cache, no rebuild).
- Revert a journal via the Sync tab, then re-approve: fresh index is built
  (reverted entities no longer resolve).