"""Journal-revert routes: per-journal summaries and journal-granularity revert."""

from flask import Blueprint, jsonify, request

from kanka_wiki_updater.cli import revert as revert_core
from kanka_wiki_updater.review.web.deps import _sync_lock, make_client
from kanka_wiki_updater.review.web.entity_index import _invalidate_entity_index
from kanka_wiki_updater.review.web.revert_conflicts import build_journal_summaries

bp = Blueprint('revert', __name__)


@bp.route('/api/revert/journals')
def revert_journals():
    """Per-journal summary of unreverted applied changes (Sync tab).

    Each journal: title, change/batch counts, entity names, first/last
    applied timestamps, and ``conflicts`` -- entities that another journal
    touched in a batch NEWER than this journal's oldest batch touching them
    (reverting this journal would roll those entities back over the newer
    changes). See :mod:`review.web.revert_conflicts`.
    """
    return jsonify({'journals': build_journal_summaries()})


@bp.route('/api/revert/journal', methods=['POST'])
def revert_journal_route():
    """Revert every unreverted change from one journal, delete its queue
    proposals, and un-mark it as processed so the next sync regenerates
    fresh proposals (revert_journal does all three)."""
    body = request.get_json(silent=True) or {}
    journal_key = body.get('journal_key')
    if not journal_key:
        return jsonify({'error': 'journal_key is required'}), 400

    with _sync_lock:
        if not revert_core.collect_journal_batches(journal_key):
            return jsonify({'error': f'No unreverted changes found for journal "{journal_key}"'}), 404
        client = make_client()
        result = revert_core.revert_journal(journal_key, client, collect=True)
        # Reverted entities may have been deleted or rolled back — the
        # cached index must not keep resolving them.
        _invalidate_entity_index()
    result['warnings'] = [m for r in result['results'] for m in r['messages'] if m.startswith('!')]
    return jsonify(result)
