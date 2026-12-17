"""Ingest job wiring shared by the sync launch routes.

Single home for the SSE/orchestrator callback set and the job-launch
boilerplate (single-active guard → prune → run_id → create job → attach
buffer → start), so ``run_sync`` and ``retry_journal`` cannot drift apart
again — they previously hand-built duplicated callback dicts and the retry
copy never emitted the ``journal_complete`` frame.
"""

import contextlib
import datetime

from kanka_wiki_updater.core import state as _state
from kanka_wiki_updater.review.web.sse import _prune_sync_buffers, _SSECallbackEmitter, attach_buffer
from kanka_wiki_updater.sync import sync_orchestrator
from kanka_wiki_updater.sync.sync_events import (
    PROPOSAL_STATUS_PENDING,
    PROPOSAL_TYPE_NEW_ENTITY,
    PROPOSAL_TYPE_UPDATE,
    merge_callbacks,
)


def _make_ingest_callbacks(job_id, run_id):
    """Build the validated SSE/orchestrator callback set for one ingest job.

    Single source of truth for both launch paths (``/api/sync/run`` and
    ``/api/sync/retry-journal``): the two inline copies previously drifted
    — the retry path never emitted the ``journal_complete`` frame and
    ignored ``journal_entities_discovered``.  Returns the result of
    :func:`~kanka_wiki_updater.sync.sync_events.merge_callbacks`, so a
    misspelled handler key fails loudly here instead of being silently
    dropped by the pipeline.
    """
    emitter = _SSECallbackEmitter(job_id)

    def on_entity_started(entity_name, journal_name):
        key = (journal_name, entity_name)
        sync_orchestrator.set_entity_status(job_id, key, 'processing', _processed=True)
        emitter.entity_progress('processing', name=entity_name, journal_name=journal_name)

    def on_journal_entities_discovered(journal_name, entity_names):
        for name in entity_names:
            sync_orchestrator.set_entity_status(job_id, (journal_name, name), 'pending')
            emitter.entity_progress('pending', name=name, journal_name=journal_name)

    def on_llm_result(entity_name, journal_name, ok, data):
        key = (journal_name, entity_name)

        if isinstance(data, dict) and data.get('_no_proposal'):
            status = 'skipped'
            error_msg = None
        elif not ok:
            status = 'error'
            error_msg = (data.get('_llm_error') or str(data)) if data else 'LLM call failed'
        else:
            status = 'done'
            error_msg = None

        sync_orchestrator.set_entity_status(job_id, key, status, error_message=error_msg)
        # Persist the outcome so the Sync tab can offer regeneration of
        # skipped entities even after a page reload.
        _state.record_entity_result(journal_name, entity_name, status, error_message=error_msg, run_id=run_id)
        emitter.entity_progress(
            status,
            name=entity_name,
            journal_name=journal_name,
            error_message=error_msg,
        )

    def on_proposal_queued(proposal):
        emitter.proposal_pushed(
            {
                'type': proposal.get('proposal_type', PROPOSAL_TYPE_UPDATE),
                'name': proposal.get('entity_name', ''),
                'kind': proposal.get('entity_kind', ''),
                'suggested_type': proposal.get('suggested_type', ''),
                'status': PROPOSAL_STATUS_PENDING,
                'journal': proposal.get('source_journal', ''),
            }
        )

    def on_new_entity_suggestion(suggestion, journal_name):
        # New entities are "done" as soon as they're queued — no LLM
        # synopsis step like existing entities.  Mark them done here so
        # the UI shows ✓ immediately instead of waiting for the journal
        # to finish processing all its other entities.
        sync_orchestrator.set_entity_status(
            job_id, (journal_name, suggestion.get('entity_name', '')), 'done', _new_entity_queued=True
        )
        emitter.proposal_pushed(
            {
                'type': suggestion.get('proposal_type', PROPOSAL_TYPE_NEW_ENTITY),
                'name': suggestion.get('entity_name', ''),
                'kind': suggestion.get('entity_kind', ''),
                'suggested_type': suggestion.get('suggested_type', ''),
                'status': PROPOSAL_STATUS_PENDING,
                'journal': journal_name,
            }
        )

    def on_journal_completed(journal_name, entities_processed, suggestions_count):
        progress = sync_orchestrator.get_entity_progress(job_id) or {}
        keys_to_done = [
            key
            for key in list(progress.keys())
            if key[0] == journal_name and progress[key]['status'] in ('pending', 'processing')
        ]
        for key in keys_to_done:
            sync_orchestrator.set_entity_status(job_id, key, 'done')
            emitter.entity_progress('done', name=key[1], journal_name=journal_name)
        # Journal-level summary frame.  'journal_complete' is deliberately
        # not an ENTITY_STATUSES member — it's a journal boundary marker,
        # not a per-entity outcome.
        emitter.entity_progress(
            'journal_complete',
            journal_name=journal_name,
            entities_processed=entities_processed,
            suggestions_count=suggestions_count,
        )

    def on_sync_started(total_journals, total_entities_estimate):
        emitter.status_change('running')

    def on_sync_phase(phase, detail):
        # Record on the job record so the status-poll fallback (and
        # reconnects, which don't replay already-delivered frames) can
        # restore the phase text, then stream the frame to live clients.
        sync_orchestrator.set_job_phase(job_id, phase, detail)
        emitter.sync_phase(phase, detail)

    def on_sync_completed(total_proposals, total_new_entities):
        """No-op: terminal job status is owned by the orchestrator."""

    return merge_callbacks(
        {
            'entity_started': on_entity_started,
            'llm_result': on_llm_result,
            'proposal_queued': on_proposal_queued,
            'new_entity_suggestion': on_new_entity_suggestion,
            'journal_completed': on_journal_completed,
            'sync_started': on_sync_started,
            'sync_phase': on_sync_phase,
            'journal_entities_discovered': on_journal_entities_discovered,
            'sync_completed': on_sync_completed,
        }
    )


def _start_ingest_job(id_prefix, body):
    """Launch an ingest job under the orchestrator with the shared SSE wiring.

    Shared launch path for ``run_sync`` and ``retry_journal``: single-active-sync
    guard → prune stale SSE buffers → run_id → create the orchestrator job →
    build callbacks → attach the SSE buffer *before* starting the worker thread
    (so no early frames are lost).

    *body* is invoked by the worker thread as ``body(cancel_event, callbacks)``
    where *callbacks* is the validated set from :func:`_make_ingest_callbacks`.

    Returns ``(job_id, run_id)``, or ``None`` when another job is already
    running.  The frontend also guards client-side, but two tabs — or a stale
    page — could race a second start through here; callers map ``None`` to 409.
    """
    # Single-active-sync guard.
    if any(j['status'] == 'running' for j in sync_orchestrator.list_jobs()):
        return None

    _prune_sync_buffers()

    # Per-run identifier recorded on per-entity sync outcomes.
    run_id = datetime.datetime.now(datetime.timezone.utc).isoformat()

    job_id = sync_orchestrator.create_job(id_prefix=id_prefix)
    callbacks = _make_ingest_callbacks(job_id, run_id)

    # Attach the SSE buffer BEFORE starting the worker thread so no early
    # frames are lost, then start the orchestrator job.
    attach_buffer(job_id)
    # ValueError: cancelled between create and start — job stays 'cancelled'.
    with contextlib.suppress(ValueError):
        sync_orchestrator.start_job(job_id, lambda cancel_event: body(cancel_event, callbacks))
    return job_id, run_id
