"""SSE frame buffers, emitter, and stream generator for sync jobs.

Web-specific SSE frame storage: job_id -> deque of serialized SSE frames.
All job lifecycle state (status, progress, cancellation, errors) lives in
the sync_orchestrator job registry — this module keeps only what is
web-specific.  Mutations happen under ``deps._sync_lock`` (shared with the
apply/revert paths).

Buffer tradeoff (audit items 10/16, accepted for now): each job's frame
buffer is a ``deque(maxlen=500)`` consumed DESTRUCTIVELY — frames drained
by one generator instance are gone for good.  A reconnecting client
therefore replays only the buffer remainder plus the orchestrator's
entity-progress state (``set_entity_status`` state is replayed, so entity
cards survive a reconnect); frames consumed during the gap — e.g.
``proposal_pushed`` / ``sync_phase`` — are lost (proposals recover via
``/api/proposals``).  On overflow the oldest frames drop silently.  The
design also assumes a SINGLE consumer per job_id: two concurrent
consumers split the frames between them.  Fine for a localhost
single-user tool; growth beyond that (multiple devices, long-running
jobs) would need a cursor-based event log (client sends ``Last-Event-ID``,
server replays only what's missing).
"""

import json
import os
import time
from collections import deque

from kanka_wiki_updater.review.web.deps import _sync_lock
from kanka_wiki_updater.sync import sync_orchestrator
from kanka_wiki_updater.sync.sync_events import (
    EVENT_ENTITY_PROGRESS,
    EVENT_PROPOSAL_PUSHED,
    EVENT_STATUS_CHANGE,
    EVENT_SYNC_PHASE,
)

_sync_buffers: dict[str, deque] = {}

# SSE idle timeout in seconds — if no data arrives within this window, the
# generator terminates and sends ``event: end`` so clients can reconnect.
_SSE_IDLE_TIMEOUT = int(os.environ.get('SSE_IDLE_TIMEOUT', 15))


def _prune_sync_buffers():
    """Drop SSE buffers whose job no longer exists in the orchestrator registry.

    Called when new jobs are attached and on status polls so evicted jobs
    don't leak buffers in the long-running web process.
    """
    known = {j['job_id'] for j in sync_orchestrator.list_jobs()}
    with _sync_lock:
        for jid in [jid for jid in _sync_buffers if jid not in known]:
            del _sync_buffers[jid]


class _SSECallbackEmitter:
    """Wraps per-job SSE infrastructure for structured callback emission.

    Each sync job gets its own emitter instance. The emitter appends typed
    SSE frames to the job's output buffer so the SSE generator can stream
    them to connected clients.
    """

    __slots__ = ('job_id',)

    def __init__(self, job_id):
        self.job_id = job_id

    # -- helpers -----------------------------------------------------------

    def _append(self, event_type, data):
        """Append a single SSE frame to the job's buffer (under lock)."""
        if self.job_id is None:
            return  # emitter created before its job record exists
        frame = f'event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
        with _sync_lock:
            _sync_buffers.setdefault(self.job_id, deque(maxlen=500)).append(frame)

    # -- public API --------------------------------------------------------

    def emit(self, event_type, data):
        """Emit a typed SSE event to the job's buffer."""
        self._append(event_type, data)

    def entity_progress(self, status, **extra):
        """Emit an entity_progress event with *status* and optional fields."""
        payload = {'status': status}
        payload.update(extra)
        self._append(EVENT_ENTITY_PROGRESS, payload)

    def proposal_pushed(self, data):
        """Emit a proposal_pushed event (for new or updated proposals)."""
        self._append(EVENT_PROPOSAL_PUSHED, data)

    def status_change(self, status):
        """Emit a top-level status_change event."""
        self._append(EVENT_STATUS_CHANGE, {'status': status})

    def sync_phase(self, phase, detail=None):
        """Emit a sync_phase event — startup/progress marker while no entity
        cards exist yet (e.g. 'indexing', 'fetching_journals', 'discovered',
        'journal').  *detail* is a phase-specific dict or None.
        """
        self._append(EVENT_SYNC_PHASE, {'phase': phase, 'detail': detail})


def attach_buffer(job_id):
    """Create (or reset) the SSE frame buffer for *job_id* under the lock.

    Call BEFORE starting the worker thread so no early frames are lost.
    """
    with _sync_lock:
        _sync_buffers[job_id] = deque(maxlen=500)


def _progress_key_from_frame(line):
    """Return the orchestrator progress key ``(journal_name, name)`` encoded
    in a serialized ``entity_progress`` SSE frame, or None.

    ``sync_orchestrator.set_entity_status`` stores progress under the
    ``(journal_name, name)`` key, and the emitter frames produced for the
    same transition carry both fields.  Marking drained frames' keys as
    seen suppresses the duplicate replay that would otherwise deliver every
    transition twice (audit item 10 / M14).  Frames lacking either field
    (e.g. the journal-complete marker) yield None.
    """
    if not line.startswith('event: ' + EVENT_ENTITY_PROGRESS + '\n'):
        return None
    try:
        data = json.loads(line.split('data: ', 1)[1])
    except (IndexError, ValueError):
        return None
    name = data.get('name')
    journal_name = data.get('journal_name')
    if name and journal_name:
        return (journal_name, name)
    return None


def stream_job_frames(job_id):
    """Return a generator yielding SSE frames for *job_id*.

    The generator drains the job's buffer and polls the orchestrator for
    status.  If no frames arrive within ``_SSE_IDLE_TIMEOUT`` seconds, or
    if the job reaches a terminal state (completed / error / cancelled),
    the stream terminates with an ``event: end`` frame so clients can
    reconnect.  A client disconnect does NOT cancel the job — the stream
    simply closes.  Buffer frames are consumed destructively, so a
    reconnecting client resumes from the buffer REMAINDER (frames drained
    by the previous connection are lost) plus a full entity-progress
    replay — entity progress survives because ``set_entity_status`` state
    is replayed, not because frames are retained.
    """
    buffer = _sync_buffers.setdefault(job_id, deque(maxlen=500))

    def generate():
        idle_start = time.time()
        seen_progress_keys = set()  # track which progress keys already emitted
        while True:
            # Drain any buffered SSE lines from _SSECallbackEmitter.
            # Lines are already properly formatted SSE frames
            # ('event: <type>\ndata: {...}\n\n') — yield them directly
            # so the frontend receives typed events (entity_progress,
            # status_change, etc.) instead of double-wrapped message events.
            while buffer:
                line = buffer.popleft()
                key = _progress_key_from_frame(line)
                if key is not None:
                    # Mark emitter-delivered transitions as seen so the
                    # replay loop below doesn't deliver them a second time
                    # (audit item 10 / M14).
                    seen_progress_keys.add(key)
                yield line
                idle_start = time.time()  # reset on data

            # Also emit any entity progress entries that haven't been sent yet
            # (keys marked seen in the drain loop above are skipped).
            # This handles cases where set_entity_status was called directly
            # (e.g. in tests) rather than through the emitter, and keeps
            # reconnect recovery working for entries whose frames were lost.
            prog = sync_orchestrator.get_entity_progress(job_id) or {}
            for key, entry in list(prog.items()):
                if key not in seen_progress_keys:
                    yield f'event: {EVENT_ENTITY_PROGRESS}\ndata: {json.dumps(entry, ensure_ascii=False)}\n\n'
                    seen_progress_keys.add(key)
                    idle_start = time.time()

            st = sync_orchestrator.get_job_status(job_id)
            status = st['status'] if st is not None else 'cancelled'
            if status in ('completed', 'error', 'cancelled'):
                # Drain any remaining buffered events (e.g. final
                # entity completion or journal-complete events) before
                # closing the stream so the frontend sees them.
                while buffer:
                    line = buffer.popleft()
                    yield line
                yield f'event: status_change\ndata: {json.dumps({"status": status})}\n\n'
                end_payload = {'status': status, 'reason': 'job_finished'}
                if st and st.get('error'):
                    end_payload['error'] = st['error']
                yield 'event: end\ndata: ' + json.dumps(end_payload) + '\n\n'
                return
            if time.time() - idle_start > _SSE_IDLE_TIMEOUT:
                # Idle timeout — the job may still be running (e.g. a
                # long LLM call emits no events).  Carry the current
                # status so the client can reconnect instead of
                # treating this as completion.
                yield ('event: end\ndata: ' + json.dumps({'status': status, 'reason': 'idle_timeout'}) + '\n\n')
                return

            time.sleep(0.2)  # poll interval

    return generate()
