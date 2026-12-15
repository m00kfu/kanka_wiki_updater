"""Shared sync engine: apply proposals to Kanka.io.

This module contains all business logic for pushing proposals (new entity
creation, synopsis updates, relation changes) back to the Kanka API. It is
importable standalone with a mock client for unit testing — no Flask or CLI
dependencies.

Usage
-----
    from kanka_wiki_updater.sync.sync_engine import apply_proposal

``apply_proposal`` takes an explicit ``entity_index_cache`` parameter (a tuple
of ``(index_dict, name_map)`` or an empty dict to trigger a fresh build). No
module-level globals are used.
"""

import traceback

# Module-level imports (absolute) so tests can mock them at module level
# (same pattern as review_web.py).
from kanka_wiki_updater.core import config as pkg_config
from kanka_wiki_updater.core.debug import make_debug
from kanka_wiki_updater.core.entity_match import (
    get_or_build_index,
    rel_fields,
    rel_id,
    rel_owner,
    rel_target,
    resolve_entity_name,
)
from kanka_wiki_updater.core.kanka_client import KankaClient, KankaError, endpoint_for_kind
from kanka_wiki_updater.sync.proposals import APPLY_RESULT_KEYS, Proposal, validate_proposal
from kanka_wiki_updater.sync.sync_events import PROPOSAL_TYPE_NEW_ENTITY, PROPOSAL_TYPE_UPDATE

_debug = make_debug('SYNC')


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
        if ptype == PROPOSAL_TYPE_NEW_ENTITY:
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

        elif ptype == PROPOSAL_TYPE_UPDATE:
            try:
                kind_param = endpoint_for_kind(proposal['entity_kind'])
            except KankaError:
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
    if proposal.get('proposal_type') == PROPOSAL_TYPE_NEW_ENTITY:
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


def _make_relation_result(target_name, apply_entity_id):
    """Build the empty structured result for one relation change.

    Shape is load-bearing: :func:`apply_proposal` folds ``status``/``message``
    /``notes`` into its details/warnings/errors, and the ``action_taken`` /
    ``target_id`` / ``previous`` keys mirror the ``relation_results`` entries
    the revert tooling reads.
    """
    return {
        'action_taken': None,
        'target_id': None,
        'target_name': target_name,
        'owner_id': apply_entity_id,
        'previous': None,
        'status': 'noop',
        'message': None,
        'notes': [],
    }


def _has_reverse_same_type(existing_relations, target_entity_id, apply_entity_id, proposed_relation):
    """True when a same-type relation already exists in the opposite direction.

    Kanka returns 409 for an exact duplicate link in reverse (e.g., proposing
    A 'commands' B while B 'commands' A already exists), so callers guard
    against this before writing.
    """
    return any(
        rel_owner(r) == target_entity_id
        and rel_target(r) == apply_entity_id
        and (r.get('relation') if isinstance(r, dict) else getattr(r, 'relation', '')).strip().lower()
        == proposed_relation
        for r in existing_relations
    )


def _apply_delete_relation(client, proposal, rc, apply_entity_id, existing_relations, rels_memo, resolve, result):
    """Apply a ``delete`` relation change; mutates and returns *result*.

    Early-return guards: unresolved target → ``skipped``; self-relation →
    ``noop``; relation without an id → ``error``; no existing relation →
    ``noop``.  API exceptions are NOT caught here — the dispatcher's
    catch-all handles them.
    """
    target_name = rc['target_name']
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
            f'Skipped delete relation -> {target_name}: would delete a self-relation on entity {apply_entity_id}.'
        )
        return result

    existing = next((r for r in existing_relations if rel_target(r) == target_entity_id), None)
    _debug(f'    existing relation lookup: {existing is not None}')
    if existing and rel_id(existing):
        rid = rel_id(existing)
        _debug(f'    calling delete_relation eid={apply_entity_id} rid={rid}')
        client.delete_relation(apply_entity_id, rid)
        rels_memo.pop(apply_entity_id, None)  # list changed
        previous = rel_fields(existing)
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
        result['message'] = f"No existing relation to '{target_name}' found — already removed or deleted externally."
    return result


def _create_relation_change(client, proposal, rc, apply_entity_id, target_entity_id, rels_memo, result):
    """POST a new relation; mutates and returns *result*.

    API failures are captured here (not re-raised) so the message can come
    from :func:`_http_error_message`; the dispatcher's catch-all remains a
    safety net for everything else.
    """
    target_name = rc['target_name']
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


def _update_relation_change(client, proposal, rc, apply_entity_id, target_entity_id, existing, rels_memo, result):
    """PATCH an existing relation; mutates and returns *result*.

    A missing relation id (known Kanka quirk) is an ``error`` result, not an
    exception.  API failures are captured here, not re-raised.
    """
    target_name = rc['target_name']
    rid = rel_id(existing)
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
        previous = rel_fields(existing)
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


def _apply_upsert_relation(
    client, proposal, rc, action, apply_entity_id, existing_relations, rels_memo, resolve, result
):
    """Apply a ``create``/``update`` relation change; mutates and returns *result*.

    Guard chain (each an early return): unresolved target → ``skipped``;
    same-type relation in the opposite direction with no forward relation →
    ``noop`` (with an explanatory note); self-relation → ``noop``.  Then
    :func:`_relation_write_action` decides create vs update (upsert
    semantics) and delegates to :func:`_create_relation_change` /
    :func:`_update_relation_change`.
    """
    target_name = rc['target_name']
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

    existing = next((r for r in existing_relations if rel_target(r) == target_entity_id), None)

    # Detect reverse-direction relations with the same type.
    # Kanka returns 409 if trying to create the exact same relation
    # in the opposite direction (e.g., A 'commands' B and B 'commands' A).
    proposed_relation = rc.get('relation', '').strip().lower()
    has_reverse_same_type = _has_reverse_same_type(
        existing_relations, target_entity_id, apply_entity_id, proposed_relation
    )
    _debug(f'    has_reverse_same_type: {has_reverse_same_type}')
    if has_reverse_same_type:
        result['notes'].append(
            f"Relation '{proposed_relation}' already exists between this entity "
            f"and '{target_name}' (in the opposite direction — cannot create a duplicate link)."
        )
        # Guard: without a forward relation this would fall through to
        # create_relation, which Kanka rejects with 409. Skip early with
        # an explanatory noop instead (desired end state already holds —
        # the relation exists, just mirrored). Nothing is mutated, so no
        # _record_relation_result. A forward relation (existing) still
        # allows a legitimate update, so only guard the create path.
        if existing is None:
            result['status'] = 'noop'
            result['message'] = (
                f'Skipped {action} relation -> {target_name}: '
                f"'{proposed_relation}' already exists in the opposite direction."
            )
            return result

    # Guard: skip if owner and target resolve to the same entity.
    if apply_entity_id == target_entity_id:
        result['status'] = 'noop'
        result['message'] = (
            f'Skipped {action} relation -> {target_name}: would create a self-relation on entity {apply_entity_id}.'
        )
        return result

    write_action = _relation_write_action(action, existing)
    _debug(f'    write_action={write_action!r} (requested={action!r}, existing={existing is not None})')

    if write_action == 'create':
        return _create_relation_change(client, proposal, rc, apply_entity_id, target_entity_id, rels_memo, result)
    return _update_relation_change(client, proposal, rc, apply_entity_id, target_entity_id, existing, rels_memo, result)


def _apply_relation_change(client, proposal, rc, apply_entity_id, existing_relations, rels_memo, resolve):
    """Dispatch one relation change to its action handler.

    Routing only: ``delete`` → :func:`_apply_delete_relation`,
    ``create``/``update`` → :func:`_apply_upsert_relation`, unknown actions
    → skipped result.  Owns result construction and the outer exception
    guard; all branch logic lives in the handlers.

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
    result = _make_relation_result(target_name, apply_entity_id)

    try:
        if action == 'delete':
            return _apply_delete_relation(
                client, proposal, rc, apply_entity_id, existing_relations, rels_memo, resolve, result
            )

        if action in ('create', 'update'):
            return _apply_upsert_relation(
                client, proposal, rc, action, apply_entity_id, existing_relations, rels_memo, resolve, result
            )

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


def apply_proposal(client, proposal: Proposal, entity_index_cache, apply_relations=True):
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
    proposal : Proposal
        A queue proposal entry (schema: :mod:`sync.proposals`).  **Mutated
        in place** — see contract below.
    entity_index_cache : dict | tuple
        Entity resolution cache — see :func:`resolve_entity_name`.  Must be an empty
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
    This function writes back onto *proposal* in place.  The mutated keys are
    exactly :data:`proposals.APPLY_RESULT_KEYS`:
    - ``created_local_id`` / ``created_kind`` / ``created_entity_id`` — set on
      successful new-entity creation; read by the retry guard and by
      ``cli/revert.py`` (``revert_new_entity_entry``).
    - ``relation_results`` — appended per successfully applied relation
      change (see :func:`_record_relation_result`); read by ``cli/revert.py``.

    The web routes (``review/web/routes_review.py``) reload the queue from
    SQLite after applying and therefore must carry these mutated keys over to
    the reloaded copy — they iterate ``APPLY_RESULT_KEYS`` for exactly this —
    otherwise the revert tooling loses the very data it needs to undo the
    apply.
    """
    ptype_label = proposal.get('proposal_type', '?')
    ename = proposal.get('entity_name', '?')
    _debug(f'=== SYNC apply_proposal: type={ptype_label}, entity={ename} ===')
    _debug(f'  raw proposal keys: {list(proposal.keys())}')

    # --- Guard: never apply a proposal that isn't schema-complete ----------
    # Schema validation first (missing required keys / unknown type), before
    # any API call.  Never raises — folds errors into the structured result.
    schema_errors = validate_proposal(proposal)
    if schema_errors:
        _debug(f'  GUARD: rejecting {ename!r}: invalid schema — {schema_errors}')
        return {
            'ok': False,
            'message': (
                f"Cannot apply proposal for '{ename}': invalid proposal schema — "
                + '; '.join(schema_errors)
                + '. Regenerate the proposal first (Retry button) or edit it manually.'
            ),
            'warnings': [],
            'details': list(schema_errors),
        }

    # --- Guard: never apply an update whose synopsis was never generated ----
    # LLM failures queue retryable stubs with an empty ``proposed_entry`` (and
    # an ``_llm_error`` flag).  Applying one would PATCH the empty string and
    # wipe the live synopsis on Kanka.  Reject before any API call so every
    # caller (review web status/sync routes, CLI) is covered.
    if proposal.get('proposal_type') == PROPOSAL_TYPE_UPDATE:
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
        entity_index_cache = get_or_build_index(client, entity_index_cache)

    def _resolve(name):
        """Resolve a name to an entity_id against the (shared) entity index."""
        return resolve_entity_name(client, name, entity_index_cache)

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
                        f'    [{ri}] target_id={rel_target(er)!r} '
                        f'owner_id={rel_owner(er)!r} id={rel_id(er)!r} relation={rel_name!r}'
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
