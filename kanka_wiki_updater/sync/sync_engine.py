"""Shared sync engine: apply proposals to Kanka.io.

This module contains all business logic for pushing proposals (new entity
creation, synopsis updates, relation changes) back to the Kanka API. It is
importable standalone with a mock client for unit testing — no Flask or CLI
dependencies.

Usage
-----
    from kanka_wiki_updater.sync.sync_engine import apply_proposal, resolve_entity

Both functions take explicit ``entity_index_cache`` parameters (a tuple of
 ``(index_dict, name_map)`` or an empty dict to trigger a fresh build). No
module-level globals are used.
"""

import difflib
import re as _re
import sys
import traceback
from pathlib import Path

_DEBUG = bool(__import__('os').environ.get('KANKA_DEBUG'))


def _debug(*args):
    if _DEBUG:
        print('[SYNC-ENGINE DEBUG]', *args, file=sys.stderr)


if __name__ == '__main__' and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# These imports are intentionally loaded for side-effects so that tests can
# mock them at module level (same pattern as review_web.py).  The except-
# branch provides a fallback when the module is imported directly rather
# than via ``python -m``.
try:
    from .core import config as pkg_config
except ImportError:
    from kanka_wiki_updater.core import config as pkg_config

try:
    from .core.kanka_client import KankaClient
except ImportError:
    from kanka_wiki_updater.core.kanka_client import KankaClient


# Kanka API endpoint segment per entity kind (used for create/update calls).
_KIND_PARAM_MAP = {
    'character': 'characters',
    'location': 'locations',
    'organization': 'organisations',
    'creature': 'creatures',
}


# ---------------------------------------------------------------------------
# Relation helpers (extracted — used by both review_web.py and review.py)
# ---------------------------------------------------------------------------


def _rel_target(rel):
    """Extract the target_id from a Relation model or dict."""
    return getattr(rel, 'target_id', None) or (rel.get('target_id') if isinstance(rel, dict) else None)


def _rel_owner(rel):
    """Extract the owner_id from a Relation model or dict."""
    return getattr(rel, 'owner_id', None) or (rel.get('owner_id') if isinstance(rel, dict) else None)


def _rel_id(rel):
    """Extract the id from a Relation model or dict."""
    return getattr(rel, 'id', None) or (rel.get('id') if isinstance(rel, dict) else None)


def _rel_fields(rel):
    """Extract the relation label + attitude from a Relation model or dict."""
    if rel is None:
        return None
    if isinstance(rel, dict):
        return {'relation': rel.get('relation'), 'attitude': rel.get('attitude')}
    return {'relation': getattr(rel, 'relation', None), 'attitude': getattr(rel, 'attitude', None)}


def _record_relation_result(proposal, action_taken, target_id, target_name, owner_id, previous_relation):
    """Append what was actually applied so the revert tooling can undo it.

    See ``cli/revert.py`` — it reads ``proposal['relation_results']`` and
    needs the resolved ``target_id``/``owner_id`` (reciprocal changes may be
    owned by a different entity) plus the pre-change relation fields.
    """
    proposal.setdefault('relation_results', []).append(
        {
            'action_taken': action_taken,
            'target_id': target_id,
            'target_name': target_name,
            'owner_id': owner_id,
            'previous_relation': previous_relation,
        }
    )


# ---------------------------------------------------------------------------
# Entity resolution
# ---------------------------------------------------------------------------

_WIKI_LINK_RE = _re.compile(
    r'\[(?:entity|character|location|organisation|monster|deity|background|class|subrace|race):(\d+)',
)


def resolve_entity(client, name, entity_index_cache):
    """Resolve an entity name to its entity_id.

    Resolution strategy (in order):
      1. Check *entity_index_override* if present for exact match on newly-
         created entities in the same batch.
      2. Parse Kanka wiki links like ``[organisation:9419438|Zhentarim]`` to
         extract a numeric entity_id and validate it against the index.
      3. Exact substring match (case-insensitive).
      4. Fuzzy match via difflib.get_close_matches.

    Parameters
    ----------
    client : KankaClient
        API client (used only if cache is empty to build a fresh index).
    name : str
        The entity name or wiki link to resolve.
    entity_index_cache : dict | tuple
        A ``(index_dict, name_map)`` tuple from a previous call, or an empty
        dict ``{}`` to trigger a fresh index build.

    Returns
    -------
    int | None
        The Kanka entity_id, or None if resolution failed.
    """
    _debug(f'@@@ resolve_entity CALLED: {name!r} cache_has={bool(entity_index_cache)} @@@')

    # --- 1. Check override map (newly-created entities in same batch) ------
    needle = name.strip().lower()
    override_map = entity_index_cache.get('_override', {}) if isinstance(entity_index_cache, dict) else {}
    for n, eid in override_map.items():
        if n == needle:
            _debug(f'  override match: {name!r} -> {eid}')
            return eid

    # --- 2. Parse wiki link to extract entity_id ----------------------------
    wiki_match = _WIKI_LINK_RE.search(name)
    if wiki_match:
        candidate_eid = int(wiki_match.group(1))
        _debug(f"    parsed wiki link entity_id={candidate_eid} from '{name}'")
        index, name_map = _get_or_build_index(client, entity_index_cache)
        if candidate_eid in index:
            _debug(f"    wiki link eid found in index -> '{index[candidate_eid]['name']}'")
            return candidate_eid

    # --- 3. Exact / substring / fuzzy match via cached/built index ----------
    index, name_map = _get_or_build_index(client, entity_index_cache)
    _debug(f"    resolving '{name}' (needle={needle!r}), index has {len(index)} entities")

    # Exact match via pre-built map — always wins over fuzzy/substring
    if needle in name_map:
        eid = name_map[needle]
        _debug(f"    exact match found: '{index[eid]['name']}' -> eid={eid}")
        return eid

    # Substring fallback (case-insensitive)
    # Require at least 5 chars to avoid matching short words like "orders"
    # against unrelated names. For multi-word needles all words must appear
    # in order inside the candidate.
    needle_words = needle.split()
    candidates = []
    for data in index.values():
        lower_name = data['name'].lower()
        if len(needle) < 5:
            continue
        if needle not in lower_name:
            continue
        # Multi-word: every word must appear in order (not just as a substring of another word)
        if len(needle_words) > 1:
            pos = -1
            ok = True
            for nw in needle_words:
                idx = lower_name.find(nw, pos + 1)
                if idx == -1:
                    ok = False
                    break
                # Verify word boundary — the match must not be inside a longer word
                before_ok = idx == 0 or lower_name[idx - 1] in (' ', "'")
                after_idx = idx + len(nw)
                after_ok = after_idx >= len(lower_name) or lower_name[after_idx] in (' ', "'")
                if not (before_ok and after_ok):
                    ok = False
                    break
                pos = after_idx
            if not ok:
                continue
        candidates.append(data['name'])
    _debug(f"    substring candidates for '{name}': {candidates[:5]}")
    if len(candidates) == 1:
        eid = next(eid for eid, data in index.items() if data['name'] == candidates[0])
        _debug(f"    single substring match: '{candidates[0]}' -> eid={eid}")
        return eid

    # Fuzzy fallback — try Levenshtein distance via difflib (raised cutoff)
    entity_names = list(index.values())
    matches = difflib.get_close_matches(needle, [d['name'].lower() for d in entity_names], n=5, cutoff=0.8)
    _debug(f'    difflib candidates: {[d["name"] for d in entity_names[:10]]}')
    if matches:
        _debug(f"    fuzzy match candidates for '{name}': {matches[:3]}")
        for eid, data in index.items():
            if data['name'].lower() == matches[0]:
                _debug(f"    fuzzy resolved '{name}' -> '{data['name']}' (eid={eid})")
                return eid

    if not candidates and not matches:
        _debug(
            f"    no match at all for '{name}' — index has {len(index)} entities, "
            f'names include: {[d["name"] for d in entity_names[:10]]}'
        )

    return None


def build_entity_index(client):
    """One pass over characters + locations, keyed by entity_id."""
    index = {}
    for kind, rows in (('character', client.get_characters()), ('location', client.get_locations())):
        for row in rows:
            index[row['entity_id']] = {
                'kind': kind,
                'local_id': row['id'],
                'name': row['name'],
                'entry': row.get('entry') or '',
                'relations': row.get('relations') or [],
            }
    return index


def _get_or_build_index(client, entity_index_cache):
    """Return ``(index_dict, name_map)`` from cache or build fresh."""
    if isinstance(entity_index_cache, dict):
        # Cache is empty — build a fresh index
        index = build_entity_index(client)
        name_map = {}
        for eid, data in index.items():
            name_map[data['name'].strip().lower()] = eid
        _debug(f'  built entity index with {len(index)} entities')
        return index, name_map

    # Cache is a (index, name_map) tuple — use it directly
    return entity_index_cache


# ---------------------------------------------------------------------------
# Phase helpers (extracted from apply_proposal)
# ---------------------------------------------------------------------------


def _apply_synopsis(client, proposal):
    """Apply the synopsis phase: new-entity creation or synopsis update.

    Mutates *proposal* in place on successful creation (``created_local_id``,
    ``created_kind``, ``created_entity_id``) — the revert tooling and the web
    routes depend on those keys surviving a queue reload.

    Returns
    -------
    dict
        ``{'status': str, 'details': list[str], 'errors': list[str], 'fatal': bool}``
        where *status* is one of:
        - ``'ok'``      — phase succeeded (or was a no-op reuse from a retry)
        - ``'error'``   — phase failed but is non-fatal; relations may proceed
        - ``'blocked'`` — phase failed fatally and relations must not run
          (entity was created earlier but its id is unreadable; recreating
          would duplicate it)
        *fatal* mirrors ``status == 'blocked'`` for caller convenience.
    """
    result = {'status': 'ok', 'details': [], 'errors': [], 'fatal': False}
    ptype = proposal.get('proposal_type')
    ename = proposal.get('entity_name', '?')

    try:
        if ptype == 'new_entity':
            _debug(f'  creating new_entity: suggested_type={proposal.get("suggested_type")!r}')

            # --- Guard: never recreate an entity a previous attempt already created.
            # A partial apply (entity created, later phase failed) leaves
            # ``created_*`` on the proposal; the web routes persist those and keep
            # the proposal pending, so a retry re-enters this branch. Creating
            # again would silently duplicate the entity in Kanka.
            if proposal.get('created_entity_id'):
                # Entity already exists from a previous attempt — reuse its id
                # and fall through to the relations phase, which reads
                # ``created_entity_id`` for new entities.
                _debug(
                    f'  REUSE: created_entity_id={proposal["created_entity_id"]!r} already recorded — skipping creation'
                )
                result['details'].append(
                    f"Reusing entity '{ename}' created in a previous attempt "
                    f'(entity_id={proposal["created_entity_id"]})'
                )
            elif proposal.get('created_local_id'):
                # Entity was created, but the response had no readable entity_id
                # (known Kanka quirk). Recreating would silently duplicate it —
                # fail with an actionable message instead. 'blocked' status stops
                # the relations phase from stacking a misleading "no entity_id"
                # error on top.
                _debug('  GUARD: created_local_id recorded but no created_entity_id — refusing to recreate')
                result['status'] = 'blocked'
                result['fatal'] = True
                result['errors'].append(
                    f"Cannot apply proposal for '{ename}': the entity was "
                    'created in a previous attempt but its entity_id could not be read. '
                    'Resolve the entity in Kanka (or delete the draft) and update the proposal, '
                    'or reject it.'
                )
            else:
                entity_type = proposal.get('suggested_type', 'character')
                result_data = getattr(client, f'create_{entity_type}')(ename, entry=proposal.get('draft_entry', ''))
                data = result_data.get('data', {}) if isinstance(result_data, dict) else {}
                new_entity_id = data.get('entity_id')
                _debug(f'  create response: {result_data}')

                # Record what was actually created (revert.py needs this)
                proposal['created_local_id'] = data.get('id')
                proposal['created_kind'] = entity_type
                proposal['created_entity_id'] = new_entity_id

                if new_entity_id:
                    result['details'].append(f"Created {entity_type} '{ename}' (entity_id={new_entity_id})")
                else:
                    result['status'] = 'error'
                    result['errors'].append(
                        f"Created entity but couldn't read entity_id from response. Raw response: {result_data}"
                    )

        elif ptype == 'update':
            kind_param = _KIND_PARAM_MAP.get(proposal['entity_kind'])
            if kind_param is None:
                result['status'] = 'error'
                result['errors'].append(
                    f"Skipped synopsis update for '{ename}': unknown entity kind '{proposal['entity_kind']}'"
                )
            else:
                _debug(f"  updating {kind_param}/{proposal['entity_local_id']} for '{ename}'")
                client.update_entity_entry(
                    kind_param,
                    proposal['entity_local_id'],
                    proposal['proposed_entry'],
                )
                result['details'].append(f"Updated synopsis for '{ename}'")

    except Exception as e:
        _debug(f'  SYNC EXCEPTION (synopsis): type={type(e).__name__} err={e}')
        _debug(f'    full traceback:\n{traceback.format_exc()}')
        result['status'] = 'error'
        result['errors'].append(f'Sync error: {e}')

    return result


def _resolve_relation_entity_id(client, proposal, resolve):
    """Determine the entity_id whose relations a proposal's changes apply to.

    Returns ``(entity_id, error)`` — exactly one of the two is set:
    - ``(int, None)`` on success,
    - ``(None, str)`` when the entity cannot be identified (relations must be
      skipped; this replaces the old ``'entity_id' in locals()`` check and the
      string-matched "fatal errors" gate).
    """
    if proposal.get('proposal_type') == 'new_entity':
        entity_id_str = str(proposal.get('created_entity_id', ''))
        _debug(f'  new_entity: created_entity_id_raw={entity_id_str!r}')
        if entity_id_str.isdigit():
            return int(entity_id_str), None
        return (
            None,
            'Cannot resolve relations for new entity: no entity_id available. '
            'Approve the synopsis first, then retry relations.',
        )

    eid = proposal.get('entity_id')
    _debug(f'  update: entity_id from proposal={eid!r}')
    if not eid:
        eid = resolve(proposal['entity_name'])
        _debug(f"  resolved name->id for '{proposal['entity_name']}': {eid!r}")
    if eid:
        return int(eid), None
    return (
        None,
        f"Cannot find entity_id for '{proposal['entity_name']}'. Ensure the entity exists in Kanka.",
    )


def _relation_write_action(action, existing):
    """Decide create vs update for a relation change (upsert semantics).

    ``'create'`` when the change asks to create or no existing relation was
    found; ``'update'`` otherwise.  An ``update`` change on a missing
    relation upserts to a create; an explicit ``create`` on an existing
    relation stays a create (the API then rejects the duplicate with 409).
    """
    if action == 'create' or existing is None:
        return 'create'
    return 'update'


def _http_error_message(exc, target_name, verb):
    """Build an actionable error message for a failed relation write."""
    resp = getattr(exc, 'response', None)
    if resp is not None and hasattr(resp, 'status_code'):
        if verb == 'create':
            return (
                f'Failed to {verb} relation -> {target_name}: '
                f'HTTP {resp.status_code} — "{exc}". '
                'This usually means a relation already exists between these entities. '
                'Check Kanka directly and delete any duplicate, then retry.'
            )
        return (
            f'Failed to {verb} relation -> {target_name}: '
            f'HTTP {resp.status_code} — "{exc}". '
            'This may mean the relation was modified externally. Check Kanka directly.'
        )
    return f'Failed to {verb} relation -> {target_name}: {exc}'


def _apply_relation_change(client, proposal, rc, apply_entity_id, existing_relations, rels_memo, resolve):
    """Apply a single relation change and return a structured result.

    Parameters
    ----------
    client : KankaClient
    proposal : dict
        Mutated in place via :func:`_record_relation_result` when the change
        applies (revert tooling depends on ``relation_results``).
    rc : dict
        One entry of ``proposal['relation_changes']``.
    apply_entity_id : int
        Owner entity the change applies to (may differ from the proposal's
        entity for system-generated reciprocals).
    existing_relations : list
        Current relations of *apply_entity_id* (from the memoized fetch).
    rels_memo : dict
        Per-owner ``get_relations`` memo; popped after any mutation so later
        changes on the same owner re-fetch.
    resolve : callable
        ``name -> entity_id | None`` resolver against the shared index.

    Returns
    -------
    dict
        ``{'action_taken', 'target_id', 'target_name', 'owner_id', 'previous',
        'status', 'message', 'notes'}`` where *status* is one of
        ``'applied'`` (mutation happened, recorded for revert), ``'noop'``
        (nothing to do — informational detail), ``'skipped'`` (warning —
        target/owner unresolvable or self-relation guard), or ``'error'``
        (API failure). *message* is the terminal user-facing line; *notes*
        carries intermediate context (e.g. reverse-direction detection) that
        should be shown alongside it.
    """
    target_name = rc['target_name']
    action = (rc.get('action') or '').strip().lower()
    result = {
        'action_taken': None,
        'target_id': None,
        'target_name': target_name,
        'owner_id': apply_entity_id,
        'previous': None,
        'status': 'noop',
        'message': None,
        'notes': [],
    }

    try:
        if action == 'delete':
            _debug(f'  DELETE relation -> {target_name}')
            target_entity_id = resolve(target_name)
            _debug(f"    resolved target '{target_name}' -> entity_id={target_entity_id!r}")
            if not target_entity_id:
                result['status'] = 'skipped'
                result['message'] = f'Skipped delete relation -> {target_name}: entity not found in Kanka.'
                return result
            # Guard: skip deleting self-relations.
            if apply_entity_id == target_entity_id:
                result['status'] = 'noop'
                result['message'] = (
                    f'Skipped delete relation -> {target_name}: '
                    f'would delete a self-relation on entity {apply_entity_id}.'
                )
                return result

            existing = next((r for r in existing_relations if _rel_target(r) == target_entity_id), None)
            _debug(f'    existing relation lookup: {existing is not None}')
            if existing and _rel_id(existing):
                rid = _rel_id(existing)
                _debug(f'    calling delete_relation eid={apply_entity_id} rid={rid}')
                client.delete_relation(apply_entity_id, rid)
                rels_memo.pop(apply_entity_id, None)  # list changed
                previous = _rel_fields(existing)
                _record_relation_result(
                    proposal,
                    'deleted',
                    target_entity_id,
                    target_name,
                    apply_entity_id,
                    previous,
                )
                result.update(
                    action_taken='deleted',
                    target_id=target_entity_id,
                    previous=previous,
                    status='applied',
                    message=f'Deleted relation -> {target_name}',
                )
            elif existing:
                result['status'] = 'error'
                result['message'] = (
                    f'Cannot delete relation -> {target_name}: API did not return a '
                    f'relation id. Raw relation object: {existing}. '
                    f'Try deleting manually in Kanka.'
                )
            else:
                result['status'] = 'noop'
                result['message'] = (
                    f"No existing relation to '{target_name}' found — already removed or deleted externally."
                )
            return result

        if action in ('create', 'update'):
            _debug(f'  {action.upper()} relation -> {target_name} (relation={rc.get("relation")!r})')
            target_entity_id = resolve(target_name)
            if target_entity_id:
                _debug(f"    resolved target '{target_name}' -> entity_id={target_entity_id}")
            else:
                _debug(f"    FAILED to resolve '{target_name}' — entity not found in Kanka index")

            if not target_entity_id:
                result['status'] = 'skipped'
                result['message'] = f'Skipped {action} relation -> {target_name}: entity not found in Kanka.'
                return result

            existing = next((r for r in existing_relations if _rel_target(r) == target_entity_id), None)

            # Detect reverse-direction relations with the same type.
            # Kanka returns 409 if trying to create the exact same relation
            # in the opposite direction (e.g., A 'commands' B and B 'commands' A).
            proposed_relation = rc.get('relation', '').strip().lower()
            has_reverse_same_type = any(
                _rel_owner(r) == target_entity_id
                and _rel_target(r) == apply_entity_id
                and (r.get('relation') if isinstance(r, dict) else getattr(r, 'relation', '')).strip().lower()
                == proposed_relation
                for r in existing_relations
            )
            _debug(f'    has_reverse_same_type: {has_reverse_same_type}')
            if has_reverse_same_type:
                result['notes'].append(
                    f"Relation '{proposed_relation}' already exists between this entity "
                    f"and '{target_name}' (in the opposite direction — cannot create a duplicate link)."
                )

            # Guard: skip if owner and target resolve to the same entity.
            if apply_entity_id == target_entity_id:
                result['status'] = 'noop'
                result['message'] = (
                    f'Skipped {action} relation -> {target_name}: '
                    f'would create a self-relation on entity {apply_entity_id}.'
                )
                return result

            write_action = _relation_write_action(action, existing)
            _debug(f'    write_action={write_action!r} (requested={action!r}, existing={existing is not None})')

            if write_action == 'create':
                _debug(f'    create_relation eid={apply_entity_id} tid={target_entity_id}')
                _debug(f'    relation_name={rc.get("relation")!r}, attitude={rc.get("attitude")!r}')
                try:
                    resp = client.create_relation(apply_entity_id, target_entity_id, rc['relation'], rc.get('attitude'))
                    rels_memo.pop(apply_entity_id, None)  # list changed
                    resp_keys = list(resp.keys()) if isinstance(resp, dict) else type(resp)
                    _debug(f'    create_relation response keys: {resp_keys}')
                    _debug(f'    create_relation response: {resp}')
                    _record_relation_result(
                        proposal,
                        'created',
                        target_entity_id,
                        target_name,
                        apply_entity_id,
                        None,
                    )
                    result.update(
                        action_taken='created',
                        target_id=target_entity_id,
                        status='applied',
                        message=f"Created relation -> {target_name}: '{rc['relation']}'",
                    )
                except Exception as create_err:
                    _debug(f'    create_relation ERR: {type(create_err).__name__}')
                    _debug(f'    full traceback:\n{traceback.format_exc()}')
                    result['status'] = 'error'
                    result['message'] = _http_error_message(create_err, target_name, 'create')
                return result

            # write_action == 'update'
            rid = _rel_id(existing)
            if not rid:
                result['status'] = 'error'
                result['message'] = (
                    f'Cannot update relation -> {target_name}: '
                    "API returned a relation without an 'id'. "
                    f'Raw: {existing}. Try updating manually in Kanka.'
                )
                return result

            _debug(f'    update_relation eid={apply_entity_id} rid={rid} rel={rc.get("relation")!r}')
            try:
                client.update_relation(
                    apply_entity_id,
                    rid,
                    relation=rc['relation'],
                    attitude=rc.get('attitude'),
                )
                rels_memo.pop(apply_entity_id, None)  # list changed
                _debug('    update_relation succeeded')
                previous = _rel_fields(existing)
                _record_relation_result(
                    proposal,
                    'updated',
                    target_entity_id,
                    target_name,
                    apply_entity_id,
                    previous,
                )
                result.update(
                    action_taken='updated',
                    target_id=target_entity_id,
                    previous=previous,
                    status='applied',
                    message=f"Updated relation -> {target_name}: '{rc['relation']}'",
                )
            except Exception as update_err:
                _debug(f'    update_relation ERR: {type(update_err).__name__}')
                _debug(f'    full traceback:\n{traceback.format_exc()}')
                result['status'] = 'error'
                result['message'] = _http_error_message(update_err, target_name, 'update')
            return result

        # Unknown action — surface it rather than silently ignoring.
        result['status'] = 'skipped'
        result['message'] = f'Skipped relation change -> {target_name}: unknown action {action!r}.'
        return result

    except Exception as e:
        _debug(f'  RELATION CHANGE EXCEPTION: type={type(e).__name__} err={e}')
        _debug(f'    full traceback:\n{traceback.format_exc()}')
        # Capture HTTP error details for actionable feedback
        resp = getattr(e, 'response', None)
        if resp is not None:
            try:
                body = resp.text[:500]
            except Exception:
                body = '<unreadable>'
            _debug(f'    response status={getattr(resp, "status_code", "?")} body={body!r}')
        result['status'] = 'error'
        result['message'] = f'Relation sync error: {e}'
        return result


# ---------------------------------------------------------------------------
# Main entry point: apply_proposal
# ---------------------------------------------------------------------------


def apply_proposal(client, proposal, entity_index_cache, apply_relations=True):
    """Apply a single proposal to Kanka.io.

    Thin assembler over two phases — :func:`_apply_synopsis` (new-entity
    creation or synopsis update) and :func:`_apply_relation_change` (one call
    per ``relation_changes`` entry).  Phases are independent: a synopsis
    failure does not abort relation processing and vice versa (only an
    unidentifiable owner entity blocks relations); the result always reports
    **both** successes (``details``) and failures (``errors``, folded into
    ``message``).

    Handles both ``new_entity`` (create in Kanka) and ``update`` (revise
    synopsis + relations for an existing entity).  Relation changes are
    processed after the synopsis so that approved new entities become valid
    relation targets within the same batch.

    Parameters
    ----------
    client : KankaClient
        An authenticated API client.
    proposal : dict
        A queue proposal entry.  **Mutated in place** — see contract below.
    entity_index_cache : dict | tuple
        Entity resolution cache — see :func:`resolve_entity`.  Must be an empty
        dict to trigger a fresh index build, or a ``(index, name_map)`` tuple.
    apply_relations : bool
        If ``False``, skip the relation-changes phase entirely (synopsis-only
        approval).  The synopsis update / new-entity creation still runs.

    Returns
    -------
    dict
        ``{'ok': bool, 'message': str, 'warnings': list[str], 'details': list[str]}``
        On failure, *message* contains the errors plus (for context) any
        details and warnings collected before the failure.

    Mutation contract (load-bearing — do not remove without updating callers)
    ------------------------------------------------------------------------
    This function writes back onto *proposal* in place:
    - ``created_local_id`` / ``created_kind`` / ``created_entity_id`` — set on
      successful new-entity creation; read by the retry guard and by
      ``cli/revert.py`` (``revert_new_entity_entry``).
    - ``relation_results`` — appended per successfully applied relation
      change (see :func:`_record_relation_result`); read by ``cli/revert.py``.

    The web routes (``review/web/__init__.py``) reload the queue from SQLite
    after applying and therefore must carry these mutated keys over to the
    reloaded copy — otherwise the revert tooling loses the very data it needs
    to undo the apply.
    """
    ptype_label = proposal.get('proposal_type', '?')
    ename = proposal.get('entity_name', '?')
    _debug(f'=== SYNC apply_proposal: type={ptype_label}, entity={ename} ===')
    _debug(f'  raw proposal keys: {list(proposal.keys())}')

    # --- Guard: never apply an update whose synopsis was never generated ----
    # LLM failures queue retryable stubs with an empty ``proposed_entry`` (and
    # an ``_llm_error`` flag).  Applying one would PATCH the empty string and
    # wipe the live synopsis on Kanka.  Reject before any API call so every
    # caller (review web status/sync routes, CLI) is covered.
    if proposal.get('proposal_type') == 'update':
        if proposal.get('_llm_error'):
            reason = f'the LLM call failed ({proposal["_llm_error"]})'
        elif not (proposal.get('proposed_entry') or '').strip():
            reason = 'the synopsis was never generated'
        else:
            reason = None
        if reason:
            _debug(f'  GUARD: rejecting update for {ename!r}: {reason}')
            return {
                'ok': False,
                'message': (
                    f"Cannot apply update proposal for '{ename}': {reason}. "
                    'Regenerate the proposal first (Retry button) or edit the synopsis manually.'
                ),
                'warnings': [],
                'details': [],
            }

    # --- Build / warm cache if needed --------------------------------------
    # An empty dict triggers a fresh index build; callers that apply several
    # proposals in a row (review web) pass a shared (index, name_map) tuple
    # instead, and register newly created entities in it themselves.
    if isinstance(entity_index_cache, dict):
        entity_index_cache = _get_or_build_index(client, entity_index_cache)

    def _resolve(name):
        """Resolve a name to an entity_id against the (shared) entity index."""
        return resolve_entity(client, name, entity_index_cache)

    # --- 1. Synopsis phase (new-entity creation or synopsis update) ---------
    synopsis = _apply_synopsis(client, proposal)
    details = list(synopsis['details'])
    errors = list(synopsis['errors'])
    warnings = []

    if synopsis['status'] == 'blocked':
        # Entity created in a previous attempt with an unreadable id — do not
        # run relations on top of the misleading error.
        return {'ok': False, 'message': '; '.join(errors), 'warnings': [], 'details': details}

    # --- 2. Relation changes -------------------------------------------------
    rel_changes = proposal.get('relation_changes', [])
    if rel_changes and not apply_relations:
        # Synopsis-only approval: synopsis synced above, relations untouched.
        details.append(f'Skipped {len(rel_changes)} relation change(s) — synopsis-only approval.')
        rel_changes = []

    if rel_changes:
        _debug(f'  relation_changes count={len(rel_changes)}')
        # Determine the entity_id whose relations the changes apply to.
        entity_id, resolve_error = _resolve_relation_entity_id(client, proposal, _resolve)
        if resolve_error:
            errors.append(resolve_error)

        # Memoized get_relations results per owner entity_id, scoped to this
        # call. Popped after any mutation so later changes on the same owner
        # re-fetch.
        rels_memo = {}
        try:
            for i, rc in enumerate(rel_changes):
                _debug(
                    f'    [{i}] action={rc.get("action")!r} target={rc.get("target_name")!r} '
                    f'relation={rc.get("relation")!r} attitude={rc.get("attitude")!r}'
                )
                if entity_id is None:
                    continue

                # Resolve the owner of this relation change.
                # For LLM-emitted entries, owner is the proposal's entity (entity_id).
                # For system-generated reciprocals, owner_name may be set to a different entity.
                rc_owner = (rc.get('owner_name') or '').strip()
                if rc_owner:
                    apply_entity_id = _resolve(rc_owner)
                    if not apply_entity_id:
                        action_label = (rc.get('action') or '').strip().lower()
                        warnings.append(
                            f'Skipped {action_label} relation -> {rc["target_name"]}: '
                            f"owner '{rc_owner}' not found in Kanka."
                        )
                        continue
                else:
                    apply_entity_id = entity_id

                # Fetch existing relations for the entity this change applies
                # to. Memoized per owner within this call: R changes on the
                # same owner share one fetch.
                if apply_entity_id not in rels_memo:
                    rels_memo[apply_entity_id] = client.get_relations(apply_entity_id)
                existing_relations = rels_memo[apply_entity_id]
                _debug(f'  existing_relations ({len(existing_relations)} total) on {apply_entity_id}:')
                for ri, er in enumerate(existing_relations):
                    rel_name = er.get('relation') if isinstance(er, dict) else getattr(er, 'relation', None)
                    _debug(
                        f'    [{ri}] target_id={_rel_target(er)!r} '
                        f'owner_id={_rel_owner(er)!r} id={_rel_id(er)!r} relation={rel_name!r}'
                    )

                rr = _apply_relation_change(
                    client, proposal, rc, apply_entity_id, existing_relations, rels_memo, _resolve
                )
                details.extend(rr['notes'])
                if rr['status'] in ('applied', 'noop'):
                    details.append(rr['message'])
                elif rr['status'] == 'skipped':
                    warnings.append(rr['message'])
                else:  # 'error'
                    errors.append(rr['message'])
        except Exception as e:
            _debug(f'  RELATION SYNC OUTER EXCEPTION: type={type(e).__name__} err={e}')
            _debug(f'    full traceback:\n{traceback.format_exc()}')
            errors.append(f'Relation sync error: {e}')

    # --- 3. Assemble result ------------------------------------------------
    if errors:
        msg = '; '.join(errors)
        if details:
            msg += ' | Details: ' + '; '.join(details)
        if warnings:
            msg += ' | Warnings: ' + '; '.join(warnings)
        return {'ok': False, 'message': msg, 'warnings': list(warnings), 'details': list(details)}

    result_msg = '; '.join(details)
    if warnings:
        result_msg += ' | Warnings: ' + '; '.join(warnings)
    return {'ok': True, 'message': result_msg, 'warnings': list(warnings), 'details': list(details)}
