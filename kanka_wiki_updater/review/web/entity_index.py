"""Shared entity caches for the web layer.

Two process-wide TTL caches live here:

- the shared entity index (``_entity_index_cache``) used by the apply paths —
  rebuilding it (paginated fetches across all four entity kinds) costs several
  paced requests and dominated batch-approve time when every proposal rebuilt
  it. All access happens under ``deps._sync_lock`` (every apply/revert path
  holds it).
- the datalist entity list (``_entities_list_cache``) backing ``/api/entities``
  autocomplete — a full pagination pass would otherwise run on every page load.
  Deliberately NOT lock-guarded (see ``_entities_list``).

Staleness is bounded by ENTITY_INDEX_CACHE_TTL for both; reverts invalidate
immediately, and entities created during review are inserted into the caches so
later proposals resolve them as relation targets and autocomplete offers them
right away.
"""

import logging
import time

from kanka_wiki_updater.core import entity_match
from kanka_wiki_updater.core.debug import make_debug

logger = logging.getLogger(__name__)
_debug = make_debug('WEB')

ENTITY_INDEX_CACHE_TTL = 300.0
_entity_index_cache = None  # (index_dict, name_map, built_at) or None
_entities_list_cache = None  # ([{'id', 'name'}], built_at) or None


def _invalidate_entity_index():
    """Drop the shared entity-index and datalist-list caches (call after Kanka entity changes)."""
    global _entity_index_cache, _entities_list_cache
    _entity_index_cache = None
    _entities_list_cache = None


def _entities_list(client):
    """Return the datalist entity list ``[{'id', 'name'}, ...]``, rebuilding only when missing or stale.

    The build is a full pagination pass across all four entity kinds behind the
    process-wide token bucket, so repeated page loads must not re-trigger it.
    Deliberately NOT guarded by ``deps._sync_lock``: this is an independent
    global, and a concurrent cold build (e.g. page load racing an approval
    refresh) is benign — the token bucket paces both passes and the last write
    wins. Holding the lock would instead block all apply/revert paths during a
    cold page-load build.
    """
    global _entities_list_cache
    now = time.monotonic()
    if _entities_list_cache is None or (now - _entities_list_cache[1]) > ENTITY_INDEX_CACHE_TTL:
        entities = []
        for kind in ('character', 'location', 'organization', 'creature'):
            try:
                items = client.fetch_by_kind(kind)
                for item in items or []:
                    entities.append({'id': item.get('id'), 'name': item.get('name', '')})
            except Exception as exc:
                # Skip this kind on failure — don't block others
                logger.warning('Skipping entity kind %s: %s', kind, exc)
        _entities_list_cache = (entities, now)
        _debug(f'built entities datalist with {len(entities)} entities')
    return _entities_list_cache[0]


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
    global _entities_list_cache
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
    # Mirror the new entity into the datalist list cache when warm, so it is
    # immediately offered in relation-target autocomplete (audit M22). Only
    # append when the cache exists — never force a rebuild. Dedupe by id:
    # the apply route re-registers on retry (sync_engine REUSE branch).
    if _entities_list_cache is not None:
        entities = _entities_list_cache[0]
        local_id = proposal.get('created_local_id')
        if not any(e.get('id') == local_id for e in entities):
            entities.append({'id': local_id, 'name': name})
            _debug(f'appended created entity {name!r} (local_id={local_id}) to entities datalist cache')
