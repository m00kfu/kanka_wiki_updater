"""Sync-tab routes: pipeline jobs, SSE stream, cancellation, entity results."""

import datetime

from flask import Blueprint, Response, jsonify, request

from kanka_wiki_updater.core import config as pkg_config
from kanka_wiki_updater.core import state as _state
from kanka_wiki_updater.review.web.deps import _sync_lock, make_client
from kanka_wiki_updater.review.web.entity_index import _shared_entity_index
from kanka_wiki_updater.review.web.sse import _prune_sync_buffers, _sync_buffers, stream_job_frames
from kanka_wiki_updater.review.web.sync_jobs import _start_ingest_job
from kanka_wiki_updater.sync import sync_orchestrator

bp = Blueprint('sync', __name__)


@bp.route('/api/sync/run', methods=['POST'])
def run_sync():
    """Start a sync pipeline run in-process (no subprocess).

    Registers the job with the sync orchestrator via the two-phase API
    (create -> attach SSE buffer -> start) so lifecycle state, entity
    progress, and cancellation live in the orchestrator's job registry;
    the web layer keeps only the SSE frame buffer.  The SSE generator at
    ``/api/sync/output`` streams typed events to connected clients.
    """

    def _run_body(cancel_event, callbacks):
        # Import here to avoid circular imports at module level
        from kanka_wiki_updater.sync.ingest_journal import run_ingest

        client = make_client()
        run_ingest(
            client=client,
            callbacks=callbacks,
            limit=pkg_config.JOURNAL_BATCH_LIMIT,
            cancelled_event=cancel_event,
        )

    started = _start_ingest_job('sync', _run_body)
    if started is None:
        return jsonify({'error': 'A sync job is already running'}), 409
    return jsonify({'job_id': started[0], 'status': 'running'})


@bp.route('/api/sync/output')
def sync_output():
    """SSE endpoint that streams structured progress events.

    The generator (``sse.stream_job_frames``) drains the job's buffer and
    polls the orchestrator for status.  If no frames arrive within
    ``_SSE_IDLE_TIMEOUT`` seconds, or if the job reaches a terminal state,
    the stream terminates with an ``event: end`` frame so clients can
    reconnect.  A client disconnect does NOT cancel the job.
    """
    job_id = request.args.get('job_id')
    status_info = sync_orchestrator.get_job_status(job_id) if job_id else None
    if status_info is None:
        return Response('Job not found', status=404, mimetype='text/plain')

    # If the job is already in a terminal state, do NOT start an SSE stream.
    # Returning a non-SSE response causes EventSource to fail the connection
    # and set readyState to CLOSED — permanently halting future reconnect
    # attempts that would otherwise create an infinite GET loop.
    if status_info['status'] in ('completed', 'error', 'cancelled'):
        return Response(
            'Sync job already ' + status_info['status'],
            status=404,
            mimetype='text/plain',
        )

    return Response(stream_job_frames(job_id), mimetype='text/event-stream')


@bp.route('/api/sync/cancel', methods=['POST'])
def cancel_sync():
    """Cancel a running sync job.

    Delegates to the orchestrator, which sets the job's own cancel event
    — ``run_ingest`` checks it between journals and entities, so ingest
    stops at the next checkpoint (in-flight work completes).
    """
    job_id = request.args.get('job_id')
    if not job_id:
        return jsonify({'error': 'Job not found'}), 404
    if not sync_orchestrator.cancel_sync(job_id):
        return jsonify({'error': 'Job not found'}), 404
    return jsonify({'ok': True, 'job_id': job_id})


@bp.route('/api/sync/status')
def sync_status():
    _prune_sync_buffers()
    jobs = []
    for j in sync_orchestrator.list_jobs():
        with _sync_lock:
            output_lines_count = len(_sync_buffers.get(j['job_id'], ()))
        jobs.append(
            {
                'job_id': j['job_id'],
                'status': j['status'],
                'output_lines_count': output_lines_count,
                'started_at': j.get('started_at'),
                'finished_at': j.get('finished_at'),
                'error': j.get('error'),
                # Poll-fallback phase restore: sync-stream.js reads this to
                # recover the "indexing / fetching journals / journal X" hint
                # when SSE drops (frames already delivered don't replay).
                'phase': j.get('phase'),
            }
        )
    # Only actually-running jobs count as active. Completed/errored/
    # cancelled jobs stay in the registry for the UI's history, but must
    # not report active — callers like the batch-approve guard would block
    # forever after the first sync of the server session.
    return jsonify({'active': any(j['status'] == 'running' for j in jobs), 'jobs': jobs})


@bp.route('/api/sync/retry-journal', methods=['POST'])
def retry_journal():
    """Re-run a single journal entry through the sync pipeline.

    Useful when an entity in that journal had an error — runs only
    that journal (bypasses the processed-journal filter) so the user
    can fix transient LLM/API failures without re-running everything.

    Like :func:`run_sync`, the job is registered with the sync
    orchestrator (two-phase) so status, progress, and cancellation are
    uniform across job types.
    """
    body = request.get_json()
    journal_name = (body or {}).get('journal', '').strip()
    if not journal_name:
        return jsonify({'error': 'Missing journal name'}), 400

    def _retry_body(cancel_event, callbacks):
        # Import here to avoid circular imports at module level
        from kanka_wiki_updater.sync.ingest_journal import run_single_journal

        # Shared retry helper: ignores the sync cursor / processed-journal
        # filter, finds the journal by exact name, and deliberately does
        # NOT mark it processed (a later re-sync can still pick it up).
        run_single_journal(make_client(), journal_name, callbacks=callbacks, cancelled_event=cancel_event)

    started = _start_ingest_job('retry', _retry_body)
    if started is None:
        return jsonify({'error': 'A sync job is already running'}), 409
    return jsonify({'job_id': started[0], 'status': 'running'})


@bp.route('/api/sync/entity-results')
def sync_entity_results():
    """Persisted per-entity sync outcomes (backs the Sync-tab skipped list)."""
    status = request.args.get('status') or None
    journal = request.args.get('journal') or None
    try:
        results = _state.get_entity_results(status=status, journal_name=journal)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500
    return jsonify({'results': results})


@bp.route('/api/sync/regenerate-entity', methods=['POST'])
def regenerate_entity():
    """Regenerate a proposal for an entity the LLM skipped during sync.

    Body: ``{'journal': '<name>'}`` (or ``journal_id``) and ``{'entity':
    '<name>'}``.  Re-runs synopsis proposal generation with a gentle
    reviewer-override note so the LLM proposes even minor updates; queues
    the result for review.  Returns ``{'ok': True, 'status':
    'queued'|'skipped'}`` or ``{'ok': False, 'error': ...}``.
    """
    body = request.get_json(silent=True) or {}
    journal_name = (body.get('journal') or '').strip()
    journal_id = body.get('journal_id')
    entity_name = (body.get('entity') or '').strip()
    if not entity_name or (not journal_name and journal_id in (None, '')):
        return jsonify({'ok': False, 'error': 'Missing journal or entity name'}), 400

    run_id = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # Import here to avoid circular imports at module level (same pattern
    # as the retry-journal endpoint above).
    from kanka_wiki_updater.sync.synopsis_generator import regenerate_skipped_entity

    try:
        client = make_client()
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Failed to initialize API client: {e}'}), 500

    # Reuse the TTL-cached shared entity index (same as the apply/regenerate
    # paths) instead of rebuilding the whole wiki on every skipped-entity
    # retry. Lock held only for the cache fetch/rebuild, never across the LLM.
    try:
        with _sync_lock:
            index_cache = _shared_entity_index(client)
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Cannot build entity index: {e}'}), 502

    result = regenerate_skipped_entity(
        client,
        journal_name=journal_name,
        journal_id=journal_id,
        entity_name=entity_name,
        index=index_cache[0],
    )

    # HTTP mapping + state persistence stay here — the generator is state-free.
    kind = result['error_kind']
    if kind == 'upstream':
        return jsonify({'ok': False, 'error': result['error']}), 502
    if kind == 'not_found':
        return jsonify({'ok': False, 'error': result['error']}), 404
    if kind == 'llm':
        _state.record_entity_result(
            result['journal'], entity_name, 'error', error_message=result['error'], run_id=run_id
        )
        return jsonify({'ok': False, 'status': 'error', 'error': result['error']})
    if result['status'] == 'skipped':
        _state.record_entity_result(result['journal'], entity_name, 'skipped', run_id=run_id)
        return jsonify({'ok': True, 'status': 'skipped', 'journal': result['journal'], 'entity': entity_name})

    _state.record_entity_result(result['journal'], entity_name, 'done', run_id=run_id)
    _state.append_to_queue([result['proposal']])
    return jsonify({'ok': True, 'status': 'queued', 'journal': result['journal'], 'entity': entity_name})
