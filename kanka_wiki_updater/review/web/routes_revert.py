"""Journal-revert routes: per-journal summaries and journal-granularity revert."""

from flask import Blueprint, jsonify, request

from kanka_wiki_updater.cli import revert as revert_core
from kanka_wiki_updater.review.web.deps import _sync_lock, make_client
from kanka_wiki_updater.review.web.entity_index import _invalidate_entity_index
from kanka_wiki_updater.review.web.revert_conflicts import build_journal_summaries
from kanka_wiki_updater.review.web.sse import _prune_sync_buffers, _SSECallbackEmitter, attach_buffer
from kanka_wiki_updater.sync import sync_orchestrator
from kanka_wiki_updater.sync.sync_events import EVENT_REVERT_PROGRESS, EVENT_REVERT_RESULT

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
    """Launch a journal revert as a managed background job.

    Validation stays synchronous (400 for a missing key, 404 when the
    journal has no unreverted changes); the revert itself runs in a worker
    thread registered with the sync orchestrator, so returns
    ``{'job_id', 'status': 'running'}`` immediately.  Live per-entry
    progress streams as ``revert_progress`` SSE frames and the final result
    as a ``revert_result`` frame on ``/api/sync/output?job_id=...``; the
    result is also retrievable from ``/api/sync/status`` once the job
    finishes (fallback when the stream drops near completion).

    A single-active guard rejects the launch with 409 while any sync or
    revert job is running — reverting concurrently would interleave Kanka
    mutations.
    """
    body = request.get_json(silent=True) or {}
    journal_key = body.get('journal_key')
    if not journal_key:
        return jsonify({'error': 'journal_key is required'}), 400

    if not revert_core.collect_journal_batches(journal_key):
        return jsonify({'error': f'No unreverted changes found for journal "{journal_key}"'}), 404

    # Single-active guard (mirrors the ingest launch path): one Kanka
    # mutation job at a time.
    if any(j['status'] == 'running' for j in sync_orchestrator.list_jobs()):
        return jsonify({'error': 'A sync or revert job is already running'}), 409

    _prune_sync_buffers()
    job_id = sync_orchestrator.create_job(id_prefix='revert')
    emitter = _SSECallbackEmitter(job_id)

    def _on_progress(phase, payload):
        emitter.emit(EVENT_REVERT_PROGRESS, {'phase': phase, **payload})

    def _body(cancel_event):
        # Hold the process-wide mutation lock for the whole revert — same
        # serialization semantics as the apply paths.  RLock lets the SSE
        # emitter append frames from this same thread while the lock is
        # held.  No cancellation support: a half-reverted journal is worse
        # than an uninterrupted one, so cancel_event is ignored.
        with _sync_lock:
            client = make_client()
            result = revert_core.revert_journal(journal_key, client, collect=True, on_progress=_on_progress)
            # Reverted entities may have been deleted or rolled back — the
            # cached index must not keep resolving them.
            _invalidate_entity_index()
            result['warnings'] = [w for r in result['results'] for w in r.get('warnings', [])]
            emitter.emit(EVENT_REVERT_RESULT, result)
            return result

    # Attach the SSE buffer BEFORE starting the worker thread so no early
    # frames are lost.
    attach_buffer(job_id)
    sync_orchestrator.start_job(job_id, _body)
    return jsonify({'job_id': job_id, 'status': 'running'})
