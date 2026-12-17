"""Review-tab routes: proposal queue, editing, applying, regeneration."""

import logging

from flask import Blueprint, jsonify, render_template, request

from kanka_wiki_updater.core import state as _state
from kanka_wiki_updater.core.debug import make_debug
from kanka_wiki_updater.review import queue_manager
from kanka_wiki_updater.review.web.deps import _sync_lock, make_client
from kanka_wiki_updater.review.web.entity_index import _register_created_entity, _shared_entity_index
from kanka_wiki_updater.sync import sync_engine, synopsis_generator
from kanka_wiki_updater.sync.proposals import APPLY_RESULT_KEYS
from kanka_wiki_updater.sync.sync_events import (
    APPLY_REVIEW_STATUSES,
    PROPOSAL_STATUS_PENDING,
    PROPOSAL_TYPE_NEW_ENTITY,
    PROPOSAL_TYPE_UPDATE,
    REVIEW_STATUSES,
)

_debug = make_debug('WEB')

logger = logging.getLogger(__name__)

bp = Blueprint('review', __name__)


@bp.route('/')
def index():
    data = queue_manager.load_queue()
    return render_template('index.html', PROPOSALS=data['proposals'])


@bp.route('/api/proposals')
def get_proposals():
    data = queue_manager.load_queue()
    queue = data['proposals']
    status_filter = request.args.get('status')
    type_filter = request.args.get('type')

    if status_filter:
        queue = [p for p in queue if p.get('status') == status_filter]
    if type_filter:
        queue = [p for p in queue if p.get('proposal_type') == type_filter]

    return jsonify(queue)


@bp.route('/api/proposals/<proposal_id>/status', methods=['POST'])
def update_status(proposal_id):
    data = queue_manager.load_queue()
    queue = data['proposals']
    proposal = queue_manager.find_proposal(queue, proposal_id)
    if proposal is None:
        return jsonify({'error': 'Proposal not found'}), 404

    body = request.get_json()
    status_value = body.get('status')
    if status_value not in REVIEW_STATUSES:
        return jsonify({'error': f'Invalid status. Must be one of {REVIEW_STATUSES}'}), 400

    sync_result = None
    if status_value in APPLY_REVIEW_STATUSES:
        with _sync_lock:
            # Idempotency re-check (H2 defense in depth): reload the queue and
            # require the proposal to still be pending before writing to the
            # live Kanka wiki. Two concurrent requests (two tabs, batch +
            # single race) would otherwise both apply — duplicating entities
            # and relations. Partial failures keep status 'pending', so a
            # retry passes this check.
            data = queue_manager.load_queue()
            proposal = queue_manager.find_proposal(data['proposals'], proposal_id)
            if proposal is None:
                return jsonify({'error': 'Proposal not found'}), 404
            if proposal.get('status') != PROPOSAL_STATUS_PENDING:
                return jsonify({'error': 'Proposal already applied or rejected'}), 409
            client = make_client()
            index_cache = _shared_entity_index(client)
            sync_result = sync_engine.apply_proposal(
                client,
                proposal,
                index_cache,
                apply_relations=(status_value == 'approved_all'),
            )
            # Created entities must resolve as relation targets for later
            # proposals in the batch — register them in the shared index
            # (even on partial failure: the entity exists in Kanka).
            if proposal.get('created_entity_id'):
                _register_created_entity(proposal, index_cache)
            if sync_result['ok']:
                # Persist the applied status while still holding the lock: a
                # concurrent request's re-check above must not see stale
                # 'pending' and apply a second time. The post-lock reload +
                # save below rewrites the same state for the response.
                queue_manager.update_status(proposal, status_value)
                _state.save_queue(data)
        # apply_proposal mutated this dict in place (created_local_id,
        # relation_results, ...). The reload below fetches a fresh copy
        # from SQLite, so carry those mutations over — otherwise the
        # revert tooling loses the very data it needs to undo the apply.
        applied = proposal
        data = queue_manager.load_queue()
        queue = data['proposals']
        proposal = queue_manager.find_proposal(queue, proposal_id)
        if proposal is None:
            # Removed concurrently (e.g. journal revert) — keep the
            # applied dict so the batch log still records what happened.
            proposal = applied
        for key in APPLY_RESULT_KEYS:
            if key in applied:
                proposal[key] = applied[key]
        if not sync_result['ok']:
            # Persist partial mutations (e.g. created_* from a successful
            # entity creation whose relations then failed) so a later
            # revert can still undo them. Status stays unchanged.
            _state.save_queue(data)
            return jsonify(
                {
                    'proposal': proposal,
                    'ok': False,
                    'sync_error': True,
                    'sync_message': sync_result['message'],
                }
            ), 409

    queue_manager.update_status(proposal, status_value)
    if sync_result and sync_result.get('ok'):
        _state.log_applied_batch([proposal])
    _state.save_queue(data)
    result = {'proposal': proposal, 'ok': True}
    if sync_result:
        result['sync'] = sync_result
    return jsonify(result)


@bp.route('/api/proposals/<proposal_id>/edit', methods=['POST'])
def edit_proposal(proposal_id):
    data = queue_manager.load_queue()
    queue = data['proposals']
    proposal = queue_manager.find_proposal(queue, proposal_id)
    if proposal is None:
        return jsonify({'error': 'Proposal not found'}), 404

    body = request.get_json()
    entry_text = body.get('entry', '')

    queue_manager.edit_proposal_text(proposal, entry_text)
    # Non-empty hand-entered text means the proposal now has content, so
    # any stale ``_llm_error`` flag (LLM-failure stubs) is cleared — the
    # apply guard would otherwise keep rejecting it.
    if entry_text.strip():
        proposal.pop('_llm_error', None)
    _state.save_queue(data)
    return jsonify({'proposal': proposal, 'ok': True})


@bp.route('/api/proposals/<proposal_id>/relation', methods=['POST'])
def update_relation(proposal_id):
    data = queue_manager.load_queue()
    queue = data['proposals']
    proposal = queue_manager.find_proposal(queue, proposal_id)
    if proposal is None:
        return jsonify({'error': 'Proposal not found'}), 404

    body = request.get_json()
    action = (body.get('action') or '').strip().lower()
    target_name = body.get('target_name', '')

    if action == 'create':
        queue_manager.add_relation_change(
            proposal,
            action,
            target_name,
            relation=body.get('relation', ''),
            attitude=body.get('attitude', ''),
            reason=body.get('reason', ''),
            owner_name=body.get('owner_name', ''),
        )

    elif action == 'delete':
        if not queue_manager.delete_relation_change(proposal, target_name):
            return jsonify({'error': f"No relation to '{target_name}' found"}), 404

    elif action == 'update':
        update_fields = {
            'relation': body.get('relation', ''),
            'attitude': body.get('attitude', ''),
            'reason': body.get('reason', ''),
        }
        new_target_name = body.get('target_name')
        if new_target_name is not None and new_target_name != target_name:
            update_fields['target_name'] = new_target_name
        new_entity_id = body.get('target_entity_id')
        if new_entity_id is not None:
            update_fields['target_entity_id'] = new_entity_id

        if queue_manager.update_relation_change(proposal, target_name, **update_fields) is None:
            return jsonify({'error': f"No relation to '{target_name}' found"}), 404

    else:
        return jsonify({'error': f'Invalid action: {action}'}), 400

    _state.save_queue(data)
    return jsonify({'proposal': proposal, 'ok': True})


@bp.route('/api/proposals/<proposal_id>/regenerate', methods=['POST'])
def regenerate_proposal_route(proposal_id):
    """Re-run a truncated update or new-entity proposal through the LLM with higher token limits."""
    try:
        data = queue_manager.load_queue()
    except Exception as e:
        logger.exception('REGEN: error loading queue: %s', e)
        return jsonify({'error': str(e)}), 500
    queue = data['proposals']
    proposal = queue_manager.find_proposal(queue, proposal_id)
    if proposal is None:
        return jsonify({'error': 'Proposal not found'}), 404

    ptype = proposal.get('proposal_type', PROPOSAL_TYPE_UPDATE)
    _debug(
        'regenerate {} type={} truncated={} entity_id={} journal_id={} source_journal={}'.format(
            proposal_id,
            ptype,
            proposal.get('truncated'),
            proposal.get('entity_id'),
            proposal.get('_journal_id'),
            proposal.get('source_journal'),
        )
    )

    force = request.args.get('force', '0').lower() in ('1', 'true')

    try:
        client = make_client()
    except Exception as e:
        return jsonify({'error': f'Failed to initialize API client: {e}'}), 500

    # Fetch the TTL-cached shared entity index under the sync lock so the
    # regenerate path reuses the apply path's cache instead of rebuilding the
    # whole wiki (paginated, throttled) on every regeneration. The lock is
    # held only for the cache fetch/rebuild, never across the LLM call.
    try:
        with _sync_lock:
            index_cache = _shared_entity_index(client)
    except Exception as e:
        return jsonify({'error': f'Cannot build entity index: {e}'}), 502

    tracker = queue_manager.get_tracker()
    result = synopsis_generator.regenerate_proposal(
        client,
        proposal,
        force=force,
        relation_tracker=tracker,
        index=index_cache[0],
    )

    if not result['ok']:
        # Map error types to HTTP status codes (mirrors original route)
        err = result['error'].lower()
        if 'no meaningful change' in err or 'llm no longer suggests' in err:
            code = 409
        elif 'lacks' in err or 'cannot fetch' in err or 'cannot contact' in err:
            code = 400
        elif 'not found' in err:
            code = 404
        else:
            code = 500
        return jsonify({'error': result['error']}), code

    # Merge the new proposal into the existing queue entry.  A successful
    # regeneration means content now exists, so any stale ``_llm_error``
    # flag (LLM-failure stubs carry one) is cleared — otherwise the apply
    # guard would block the regenerated proposal and the UI would keep
    # showing the error banner.
    proposal.pop('_llm_error', None)
    if ptype == PROPOSAL_TYPE_NEW_ENTITY:
        proposal['draft_entry'] = result['proposed_entry']
        proposal['reason'] = result.get('change_summary', '')
        proposal['uncertain'] = result.get('uncertain', [])
        proposal['truncated'] = result.get('truncated', False)
    else:
        proposal['proposed_entry'] = result['proposed_entry']
        proposal['change_summary'] = result.get('change_summary', '')
        proposal['relation_changes'] = result.get('relation_changes', [])
        proposal['uncertain'] = result.get('uncertain', [])
        proposal['truncated'] = False

    _state.save_queue(data)
    return jsonify({'ok': True, 'proposal': proposal})
