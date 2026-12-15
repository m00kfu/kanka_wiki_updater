"""Meta routes: entity autocomplete, known relation types, tree state."""

import logging

from flask import Blueprint, jsonify, request

from kanka_wiki_updater.core import state as _state
from kanka_wiki_updater.review import queue_manager
from kanka_wiki_updater.review.web.deps import make_client

logger = logging.getLogger(__name__)

bp = Blueprint('meta', __name__)


@bp.route('/api/entities')
def get_entities():
    """Return all known entities (characters, locations, organisations, creatures) for datalist autocomplete."""
    client = make_client()
    entities = []
    for kind in ('character', 'location', 'organization', 'creature'):
        try:
            items = client.fetch_by_kind(kind)
            for item in items or []:
                entities.append({'id': item.get('id'), 'name': item.get('name', '')})
        except Exception as exc:
            # Skip this kind on failure — don't block others
            logger.warning('Skipping entity kind %s: %s', kind, exc)
    return jsonify({'entities': entities})


@bp.route('/api/known-relation-types')
def get_known_types():
    """Return known relation types sorted by frequency."""
    tracker = queue_manager.get_tracker()
    return jsonify(
        {
            'types': tracker.get_sorted_labels(),
            'counts': dict(tracker.known_types),
        }
    )


@bp.route('/api/known-relation-types', methods=['POST'])
def add_known_type():
    """Approve a new relation type."""
    data = request.get_json()
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'error': 'No label provided'}), 400

    queue_manager.add_known_relation_type(label)
    return jsonify({'ok': True, 'type': label})


@bp.route('/api/tree-state')
def get_tree_state():
    """Return the full _tree_state object including per-tab expand arrays and selected IDs."""
    data = queue_manager.load_queue()
    ts = data.get('_tree_state', {})
    return jsonify({'per_tab': ts.get('per_tab', {})})


@bp.route('/api/tree-state', methods=['POST'])
def update_tree_state():
    """Accept partial updates — only the fields present in the request body are merged."""
    data = queue_manager.load_queue()
    if '_tree_state' not in data:
        data['_tree_state'] = {'per_tab': {}}
    body = request.get_json() or {}
    # Merge per-tab state (only the tab key present)
    if 'per_tab' in body and isinstance(body['per_tab'], dict):
        ts = data['_tree_state'].setdefault('per_tab', {})
        for tab, val in body['per_tab'].items():
            if tab in ('new', 'reviewed', 'sync'):
                if not isinstance(ts.get(tab), dict):
                    ts[tab] = {}
                if 'expanded' in val:
                    ts[tab]['expanded'] = val['expanded']
                if 'selected_id' in val:
                    ts[tab]['selected_id'] = val['selected_id']
    _state.save_queue(data)
    return jsonify({'ok': True})
