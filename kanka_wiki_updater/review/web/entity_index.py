"""Shared entity-index cache for the web apply paths.

Rebuilding the full index (paginated fetches across all four entity kinds) costs
several paced requests and dominated batch-approve time when every proposal
rebuilt it. All access happens under ``deps._sync_lock`` (every apply/revert
path holds it). Staleness is bounded by ENTITY_INDEX_CACHE_TTL; reverts
invalidate immediately, and entities created during review are inserted into
the cache so later proposals resolve them as relation targets.
"""

import time

from kanka_wiki_updater.core import entity_match
from kanka_wiki_updater.core.debug import make_debug

_debug = make_debug('WEB')

ENTITY_INDEX_CACHE_TTL = 300.0
_entity_index_cache = None  # (index_dict, name_map, built_at) or None


def _invalidate_entity_index():
    """Drop the shared entity-index cache (call after Kanka entity changes)."""
    global _entity_index_cache
    _entity_index_cache = None


def _shared_entity_index(client):
    """Return ``(index, name_map)``, rebuilding only when missing or stale.

    The tuple form is what ``core.entity_match.get_or_build_index`` accepts,
    so ``apply_proposal`` uses it directly without a fresh build. Mutating the
    returned ``index``/``name_map`` mutates the cache (used for insert-on-create).
    """
    global _entity_index_cache
    now = time.monotonic()
    if _entity_index_cache is None or (now - _entity_index_cache[2]) > ENTITY_INDEX_CACHE_TTL:
        index = entity_match.build_entity_index(client)
        name_map = entity_match.build_name_map(index)
        _entity_index_cache = (index, name_map, now)
        _debug(f'built shared entity index with {len(index)} entities')
    return _entity_index_cache[0], _entity_index_cache[1]


def _register_created_entity(proposal, index_cache):
    """Add a freshly created entity to the shared index cache so later
    proposals in the same batch can resolve it as a relation target.

    This is the insert-on-create mechanism that replaces per-proposal index
    rebuilds; without it, relations pointing at entities created earlier in
    the batch would not resolve until the cache expires.
    """
    index, name_map = index_cache
    name = (proposal.get('entity_name') or '').strip()
    if not name:
        return
    try:
        eid = int(proposal.get('created_entity_id'))
    except (TypeError, ValueError):
        return  # no readable entity_id — nothing to register
    index[eid] = {
        'kind': proposal.get('created_kind') or 'character',
        'local_id': proposal.get('created_local_id'),
        'name': name,
        'entry': proposal.get('draft_entry', '') or '',
        'relations': [],
    }
    name_map[name.lower()] = eid
    _debug(f'registered created entity {name!r} (eid={eid}) in shared index')
