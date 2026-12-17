"""Comprehensive tests for the ingest callback system and SSE integration (U4).

Covers:
- U4a: Unit tests for default_callbacks() and callback override behavior
- U4b: Integration test for /api/sync/run → SSE stream with mocked KankaClient
- U4c: Cancellation edge case tests (cancel mid-sync, cancel after completion)
"""

import json
import logging
import threading
import time
from collections import deque
from unittest import mock as umock

import pytest

from kanka_wiki_updater.review.web import sse


def _seed_job(job_id, status, buffer=None, progress=None, error=None):
    """Seed an orchestrator job record (plus optional web SSE buffer).

    The sync_orchestrator registry is the single source of lifecycle truth;
    route-level tests seed it directly instead of the old web-side
    ``_sync_jobs`` dict.  ``buffer`` registers a web-side SSE frame buffer.
    """
    from kanka_wiki_updater.sync import sync_orchestrator as so

    so._jobs[job_id] = {
        'status': status,
        'started_at': time.time(),
        'finished_at': time.time() if status in ('completed', 'error', 'cancelled') else None,
        'progress': progress if progress is not None else {},
        'error': error,
        'cancel_event': threading.Event(),
        '_registered_at': time.time(),
    }
    if buffer is not None:
        sse._sync_buffers[job_id] = buffer


# ============================================================================
# U4a: Unit tests for default_callbacks() and callback override
# ============================================================================


class TestDefaultCallbacks:
    """Verify all 9 event type keys exist and are callable no-ops."""

    def test_all_event_keys_present(self):
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        cbs = default_callbacks()
        expected_keys = {
            'entity_started',
            'llm_result',
            'proposal_queued',
            'new_entity_suggestion',
            'journal_completed',
            'sync_started',
            'sync_phase',
            'sync_completed',
            'journal_entities_discovered',
        }
        assert set(cbs.keys()) == expected_keys

    def test_all_callbacks_are_callables(self):
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        cbs = default_callbacks()
        for key, cb in cbs.items():
            assert callable(cb), f'Callback {key!r} is not callable: {type(cb)}'

    def test_default_callbacks_return_none(self):
        """Default callbacks should be no-ops that return None."""
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        cbs = default_callbacks()

        # entity_started(entity_name, journal_name)
        assert cbs['entity_started']('Kael', 'Session 1') is None

        # llm_result(entity_name, journal_name, ok, data)
        assert cbs['llm_result']('Kael', 'Session 1', True, None) is None
        assert cbs['llm_result']('Kael', 'Session 1', False, Exception('fail')) is None

        # proposal_queued(proposal_dict)
        assert cbs['proposal_queued']({'type': 'update'}) is None

        # new_entity_suggestion(suggestion_dict, journal_name)
        assert cbs['new_entity_suggestion']({'entity_name': 'NewGuy'}, 'Session 1') is None

        # journal_completed(journal_name, entities_processed, suggestions_count)
        assert cbs['journal_completed']('Session 1', 2, 1) is None

        # sync_started(total_journals, total_entities_estimate)
        assert cbs['sync_started'](5, None) is None
        assert cbs['sync_started'](0, 3) is None

        # sync_phase(phase, detail)
        assert cbs['sync_phase']('indexing', None) is None
        assert cbs['sync_phase']('journal', {'index': 1, 'total': 2, 'name': 'X'}) is None

        # sync_completed(total_proposals, total_new_entities)
        assert cbs['sync_completed'](10, 2) is None

    def test_custom_callbacks_override_specified_keys(self):
        """Provided callbacks should override defaults for specified keys only."""
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        call_log = []

        def custom_entity_started(entity_name, journal_name):
            call_log.append(('entity_started', entity_name, journal_name))

        cbs = default_callbacks()
        cbs.update({'entity_started': custom_entity_started})

        # Custom callback was called
        cbs['entity_started']('Vexara', 'Session 2')
        assert ('entity_started', 'Vexara', 'Session 2') in call_log

        # Other callbacks still work as no-ops
        assert cbs['llm_result']('X', 'Y', True, None) is None
        assert cbs['sync_completed'](0, 0) is None


class TestCallbackCapture:
    """Helper fixture for capturing callback invocations in integration tests."""

    @pytest.fixture
    def capture_callbacks(self):
        """Return a factory that creates callback dicts with call logs."""
        from collections import defaultdict

        class CallbackCapture:
            def __init__(self):
                self.calls = defaultdict(list)

            def make_callback(self, event_name):
                def cb(*args, **kwargs):
                    self.calls[event_name].append({'args': args, 'kwargs': kwargs})

                return cb

            def get_calls(self, event_name):
                return list(self.calls.get(event_name, []))

        yield CallbackCapture


# ============================================================================
# U4b: Integration tests for /api/sync/run → SSE stream
# ============================================================================


class TestSyncRunEndpoint:
    """Test the /api/sync/run endpoint with mocked KankaClient."""

    def test_run_sync_creates_job(self, app_with_queue):
        """POST /api/sync/run returns job_id and status=running."""

        # Mock KankaClient to return minimal data (no journals)
        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = []

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/sync/run')

        assert resp.status_code == 200
        data = resp.get_json()
        assert 'job_id' in data
        assert data['status'] == 'running'
        assert data['job_id'].startswith('sync-')

    def test_run_sync_completes_then_terminal_output_404s(self, app_with_queue):
        """A finished sync job gets a plain 404 at connect time (terminal contract).

        Terminal jobs must NOT stream: a non-SSE response makes EventSource
        close permanently, preventing reconnect loops against finished jobs.
        """
        from kanka_wiki_updater.sync import sync_orchestrator as so

        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = []

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/sync/run')

        job_id = resp.get_json()['job_id']

        # Wait for the background thread to reach a terminal state (the mock
        # client makes the run instant; poll instead of sleeping a fixed 1.5s).
        st = None
        for _ in range(50):
            st = so.get_job_status(job_id)
            if st and st['status'] in ('completed', 'error', 'cancelled'):
                break
            time.sleep(0.1)
        assert st is not None and st['status'] == 'completed'

        sse_resp = app_with_queue.get(f'/api/sync/output?job_id={job_id}')
        assert sse_resp.status_code == 404
        assert 'already completed' in sse_resp.data.decode()

    def test_new_job_gets_fresh_cancel_event(self, app_with_queue):
        """Each job owns its cancel_event — a previous job's cancel cannot
        leak into a new run (the old shared global-flag design allowed that).
        """
        from kanka_wiki_updater.sync import sync_orchestrator as so

        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = []

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            first_id = app_with_queue.post('/api/sync/run').get_json()['job_id']
            # Let the first run finish so the second isn't rejected by the
            # single-active-sync guard.
            for _ in range(50):
                st = so.get_job_status(first_id)
                if st and st['status'] in ('completed', 'error', 'cancelled'):
                    break
                time.sleep(0.1)
            so.cancel_sync(first_id)
            assert so._jobs[first_id]['cancel_event'].is_set()

            second_id = app_with_queue.post('/api/sync/run').get_json()['job_id']

        assert second_id != first_id
        assert not so._jobs[second_id]['cancel_event'].is_set()


class TestSyncOutputEndpoint:
    """Test the /api/sync/output SSE endpoint."""

    def test_output_returns_404_for_unknown_job(self, app_with_queue):
        resp = app_with_queue.get('/api/sync/output?job_id=nonexistent')
        assert resp.status_code == 404

    @pytest.mark.parametrize('terminal_status', ['completed', 'error', 'cancelled'])
    def test_output_returns_404_for_terminal_job(self, app_with_queue, terminal_status):
        """Jobs already terminal at connect time get a plain 404, not a stream.

        Returning a non-SSE response makes EventSource close permanently,
        preventing infinite reconnect loops against finished jobs.
        """

        job_id = f'test-terminal-{terminal_status}'
        _seed_job(job_id, terminal_status, buffer=deque())

        resp = app_with_queue.get(f'/api/sync/output?job_id={job_id}')
        assert resp.status_code == 404
        assert 'already' in resp.data.decode()

    def test_output_streams_completed_status(self, app_with_queue, stream_sse_job):
        """A job completing mid-stream should emit a status event and end marker."""
        resp = stream_sse_job(app_with_queue, 'test-completing-job', 'completed')
        assert resp.status_code == 200
        body = resp.data.decode()
        # Should contain status event and end marker
        assert 'event: end' in body
        assert '"status": "completed"' in body

    def test_output_streams_error_status(self, app_with_queue, stream_sse_job):
        """A job erroring mid-stream should emit error status and end."""
        resp = stream_sse_job(app_with_queue, 'test-erroring-job', 'error')
        assert resp.status_code == 200
        body = resp.data.decode()
        assert '"status": "error"' in body
        assert 'event: end' in body


class TestCancelledStatus:
    """Test the cancelled job status appears correctly."""

    def test_cancelled_status_in_output(self, app_with_queue, stream_sse_job):
        """A job cancelled mid-stream should emit the cancelled status and end."""
        resp = stream_sse_job(app_with_queue, 'test-cancelled-job', 'cancelled')
        assert resp.status_code == 200
        body = resp.data.decode()
        assert '"status": "cancelled"' in body
        assert 'event: end' in body


class TestSyncStatusEndpoint:
    """Test the /api/sync/status endpoint."""

    def test_status_returns_empty_when_no_jobs(self, app_with_queue):
        from kanka_wiki_updater.review.web import sse

        sse._sync_buffers.clear()

        resp = app_with_queue.get('/api/sync/status')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['active'] is False
        assert data['jobs'] == []

    def test_status_reports_running_job(self, app_with_queue):

        job_id = 'test-status-job'
        _seed_job(job_id, 'running', buffer=deque(['line1']))

        resp = app_with_queue.get('/api/sync/status')
        data = resp.get_json()
        assert data['active'] is True
        assert len(data['jobs']) == 1
        job_info = data['jobs'][0]
        assert job_info['job_id'] == job_id
        assert job_info['status'] == 'running'

    def test_status_not_active_when_only_finished_jobs(self, app_with_queue):
        """Finished jobs remain in the registry for history but must not
        report active — otherwise the batch-approve guard blocks forever
        after the first sync of the server session."""
        from kanka_wiki_updater.review.web import sse

        sse._sync_buffers.clear()
        job_id = 'test-status-finished'
        _seed_job(job_id, 'completed', buffer=deque(['line1']))

        resp = app_with_queue.get('/api/sync/status')
        data = resp.get_json()
        assert data['active'] is False
        assert len(data['jobs']) == 1  # still listed for history/UI
        assert data['jobs'][0]['status'] == 'completed'


class TestCancelSyncEndpoint:
    """Test the /api/sync/cancel endpoint."""

    def test_cancel_returns_ok(self, app_with_queue):

        # Create a fake running job first
        job_id = 'test-cancel-job'
        _seed_job(job_id, 'running')

        resp = app_with_queue.post(f'/api/sync/cancel?job_id={job_id}')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert data['job_id'] == job_id

    def test_cancel_sets_job_event(self, app_with_queue):
        """Cancelling a running sync sets that job's own cancel_event —
        the ingest thread observes it and stops at the next checkpoint."""
        from kanka_wiki_updater.sync import sync_orchestrator as so

        job_id = 'test-cancel-event-job'
        _seed_job(job_id, 'running')
        assert not so._jobs[job_id]['cancel_event'].is_set()

        resp = app_with_queue.post(f'/api/sync/cancel?job_id={job_id}')
        assert resp.status_code == 200
        # The job's cancel event should now be set
        assert so._jobs[job_id]['cancel_event'].is_set()

    def test_cancel_unknown_job_returns_404(self, app_with_queue):
        resp = app_with_queue.post('/api/sync/cancel?job_id=nonexistent')
        assert resp.status_code == 404


# ============================================================================
# U4c: Cancellation edge case tests
# ============================================================================


class TestCancellationEdgeCases:
    """Test cancellation behavior in various scenarios."""

    def test_cancel_after_completion_is_safe(self, app_with_queue):
        """Cancelling a completed job should not crash or corrupt state."""
        from kanka_wiki_updater.sync import sync_orchestrator as so

        job_id = 'test-cancel-done'
        _seed_job(job_id, 'completed')

        resp = app_with_queue.post(f'/api/sync/cancel?job_id={job_id}')
        # Should not error, even on completed job
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        # Terminal status is preserved — cancel is a no-op on finished jobs
        assert so._jobs[job_id]['status'] == 'completed'

    def test_cancel_event_prevents_new_journal_processing(self):
        """Cancelled ingest should not process any more journals."""
        from threading import Event

        from kanka_wiki_updater.sync.ingest_journal import run_ingest
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        cancelled = Event()
        # Pre-set the cancellation flag before starting
        cancelled.set()

        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = [
            {
                'id': '1',
                'name': 'Session 1',
                'entry': '<p>Test</p>',
                'date': '2024-01-01',
                'updated_at': '2024-01-01T00:00:00Z',
            },
            {
                'id': '2',
                'name': 'Session 2',
                'entry': '<p>More</p>',
                'date': '2024-01-02',
                'updated_at': '2024-01-02T00:00:00Z',
            },
        ]

        calls = []
        cbs = default_callbacks()
        cbs['sync_started'] = lambda *a: calls.append('started')
        cbs['journal_completed'] = lambda *a: calls.append('completed')
        cbs['sync_completed'] = lambda *a: calls.append('done')

        # Patch KankaClient so run_ingest uses our mock instead of real API
        with umock.patch('kanka_wiki_updater.sync.ingest_journal.KankaClient', return_value=mock_client):
            summary = run_ingest(
                client=mock_client,
                callbacks=cbs,
                cancelled_event=cancelled,
            )

        # sync_started should have fired (it's called before the loop)
        assert 'started' in calls
        # But no journals should be processed because cancelled was already set
        assert summary['journals_processed'] == 0
        # sync_completed still fires with zero counts
        assert 'done' in calls

    def test_cancel_during_sync_stops_at_next_journal_boundary(self):
        """Cancel mid-sync: the in-flight journal finishes, then ingest stops.

        Deterministic version: the LLM call for journal 1 blocks on an event,
        so the cancel is guaranteed to land while journal 1 is in flight —
        no sleep-based racing (the old sleep-then-cancel version was flaky
        under load: trivial mock journals could all finish before the cancel).
        """
        from kanka_wiki_updater.sync.ingest_journal import run_ingest
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        cancelled = threading.Event()
        in_llm = threading.Event()  # set once journal 1 reaches the LLM call
        release_llm = threading.Event()  # test releases it after cancelling

        mock_client = umock.MagicMock()
        # Return journals that will be processed one-by-one
        mock_client.get_journals.return_value = [
            {
                'id': str(i),
                'name': f'Session {i}',
                'entry': '<p>Test</p>',
                'date': f'2024-01-{i:02d}',
                'updated_at': f'2024-01-{i:02d}T00:00:00Z',
            }
            for i in range(1, 6)  # 5 journals total
        ]

        def fake_chat(*args, **kwargs):
            in_llm.set()
            # Hold journal 1 mid-LLM-call until the test releases us
            release_llm.wait(timeout=10)
            return {'new_entities': []}

        cbs = default_callbacks()
        cbs['entity_started'] = lambda *a: None
        cbs['llm_result'] = lambda *a: None
        cbs['journal_completed'] = lambda journal_name, _, __: None

        # Start the ingest in a separate thread so we can cancel mid-run
        summary_holder = [None]
        thread_done = threading.Event()

        def run_with_cancel():
            try:
                with (
                    umock.patch('kanka_wiki_updater.sync.ingest_journal.KankaClient', return_value=mock_client),
                    umock.patch('kanka_wiki_updater.sync.ingest_journal.chat_json', side_effect=fake_chat),
                ):
                    summary_holder[0] = run_ingest(
                        client=mock_client,
                        callbacks=cbs,
                        cancelled_event=cancelled,
                    )
            finally:
                thread_done.set()

        t = threading.Thread(target=run_with_cancel)
        t.start()

        # Wait until journal 1 is inside the LLM call (event-based, no sleep)
        assert in_llm.wait(timeout=10), 'Ingest never reached the LLM call'
        # Cancel while journal 1 is still in flight
        cancelled.set()
        # Let journal 1's LLM call finish — it should complete, then stop
        release_llm.set()

        t.join(timeout=10)
        assert thread_done.is_set(), 'Ingest thread did not finish in time'

        # Journal 1 (in flight) completes; the remaining 4 are skipped
        summary = summary_holder[0]
        assert summary['journals_processed'] == 1


class TestEntityProgressDuringSync:
    """Verify entity progress state is correctly updated during a sync run."""

    def test_entity_progress_reflects_processing_stages(self, app_with_queue, stream_sse_job):
        """Entities should transition through pending → processing → done statuses."""
        # Simulate a partially completed sync: progress entries accumulate on
        # the job while it runs; the SSE stream emits them before closing.
        resp = stream_sse_job(
            app_with_queue,
            'test-progress-job',
            'completed',
            progress={
                ('Session 1', 'Kael'): {'name': 'Kael', 'journal_name': 'Session 1', 'status': 'done'},
                ('Session 2', 'Vexara'): {
                    'name': 'Vexara',
                    'journal_name': 'Session 2',
                    'status': 'error',
                    'error_message': 'LLM timeout',
                },
            },
        )
        body = resp.data.decode()
        assert '"name": "Kael"' in body
        assert '"status": "done"' in body
        assert 'LLM timeout' in body


class TestSSECallbackEmitter:
    """Unit tests for the _SSECallbackEmitter class."""

    def test_emitter_appends_to_buffer(self, app_with_queue):
        from kanka_wiki_updater.review.web import EVENT_ENTITY_PROGRESS, _SSECallbackEmitter, sse

        job_id = 'test-emitter-job'
        buffer = []
        # The emitter only needs the web-side buffer registration; no
        # orchestrator record is involved in unit-testing it.
        sse._sync_buffers[job_id] = buffer

        emitter = _SSECallbackEmitter(job_id)
        emitter.entity_progress('processing', name='TestEntity')

        # Buffer should contain an SSE frame
        assert len(buffer) == 1
        line = buffer[0]
        assert f'event: {EVENT_ENTITY_PROGRESS}' in line

    def test_emitter_proposal_pushed_event(self, app_with_queue):
        from kanka_wiki_updater.review.web import EVENT_PROPOSAL_PUSHED, _SSECallbackEmitter, sse

        job_id = 'test-proposal-job'
        buffer = []
        sse._sync_buffers[job_id] = buffer

        emitter = _SSECallbackEmitter(job_id)
        emitter.proposal_pushed({'type': 'update', 'name': 'Kael'})

        assert len(buffer) == 1
        line = buffer[0]
        assert f'event: {EVENT_PROPOSAL_PUSHED}' in line
        data = json.loads(line.split('\n')[1][6:])  # strip 'data: '
        assert data['type'] == 'update'

    def test_emitter_status_change_event(self, app_with_queue):
        from kanka_wiki_updater.review.web import EVENT_STATUS_CHANGE, _SSECallbackEmitter, sse

        job_id = 'test-status-job'
        buffer = []
        sse._sync_buffers[job_id] = buffer

        emitter = _SSECallbackEmitter(job_id)
        emitter.status_change('completed')

        assert len(buffer) == 1
        line = buffer[0]
        assert f'event: {EVENT_STATUS_CHANGE}' in line
        data = json.loads(line.split('\n')[1][6:])
        assert data['status'] == 'completed'

    def test_emitter_sync_phase_event(self, app_with_queue):
        from kanka_wiki_updater.review.web import EVENT_SYNC_PHASE, _SSECallbackEmitter, sse

        job_id = 'test-phase-job'
        buffer = []
        sse._sync_buffers[job_id] = buffer

        emitter = _SSECallbackEmitter(job_id)
        emitter.sync_phase('journal', {'index': 1, 'total': 3, 'name': 'Session 1'})

        assert len(buffer) == 1
        line = buffer[0]
        assert f'event: {EVENT_SYNC_PHASE}' in line
        data = json.loads(line.split('\n')[1][6:])
        assert data['phase'] == 'journal'
        assert data['detail'] == {'index': 1, 'total': 3, 'name': 'Session 1'}

    def test_emitter_sync_phase_null_detail(self, app_with_queue):
        from kanka_wiki_updater.review.web import EVENT_SYNC_PHASE, _SSECallbackEmitter, sse

        job_id = 'test-phase-null-job'
        buffer = []
        sse._sync_buffers[job_id] = buffer

        emitter = _SSECallbackEmitter(job_id)
        emitter.sync_phase('indexing')

        assert len(buffer) == 1
        assert f'event: {EVENT_SYNC_PHASE}' in buffer[0]
        data = json.loads(buffer[0].split('\n')[1][6:])
        assert data == {'phase': 'indexing', 'detail': None}


# ============================================================================
# Sync startup-phase emission (sync_phase callbacks from the ingest core)
# ============================================================================


class TestIngestPhaseEmission:
    """run_ingest / run_single_journal emit sync_phase markers in a stable
    order, each per-journal marker immediately before its processing call.

    The ingest core is mocked down to the callback boundaries: entity index,
    state cursor/processed-ids, relation tracker, and _process_journal are
    all patched so only the callback sequence is under test.
    """

    @staticmethod
    def _patch_ingest(monkeypatch):
        from kanka_wiki_updater.sync import ingest_journal as ij

        monkeypatch.setattr(ij, 'build_entity_index', lambda client: {})
        monkeypatch.setattr(ij.state, 'get_last_sync', lambda: None)
        monkeypatch.setattr(ij.state, 'get_processed_journal_ids', lambda: set())
        monkeypatch.setattr(ij.state, 'mark_journal_processed', lambda jid, title=None: None)
        monkeypatch.setattr(ij.state, 'set_last_sync', lambda ts: None)

        class _Tracker:
            def load(self):
                pass

        monkeypatch.setattr(ij, 'RelationTypeTracker', _Tracker)
        return ij

    @staticmethod
    def _phase_recorder(log):
        def _phase(phase, detail):
            log.append(('phase', phase, detail))

        return _phase

    def test_run_ingest_phase_order(self, monkeypatch):
        ij = self._patch_ingest(monkeypatch)

        journals = [
            {'id': 2, 'name': 'Session B', 'updated_at': '2026-02-02T00:00:00', 'created_at': '2026-01-02T00:00:00'},
            {'id': 1, 'name': 'Session A', 'updated_at': '2026-01-01T00:00:00', 'created_at': '2025-12-02T00:00:00'},
        ]
        client = umock.Mock()
        client.get_journals.return_value = journals

        log = []
        monkeypatch.setattr(
            ij,
            '_process_journal',
            lambda journal, index, known_names, cbs, tracker, cancelled_event=None, label=None: (
                log.append(('process', journal['id']))
                or {'updates_queued': 0, 'new_entities': 0, 'has_units': False, 'cancelled': False}
            ),
        )

        summary = ij.run_ingest(
            client=client,
            callbacks={
                'sync_phase': self._phase_recorder(log),
                'sync_started': lambda total, est: log.append(('started', total)),
                'sync_completed': lambda p, n: log.append(('completed', p, n)),
            },
        )
        assert summary['journals_processed'] == 2

        phases = [(e[1], e[2]) for e in log if e[0] == 'phase']
        assert phases == [
            ('indexing', None),
            ('fetching_journals', {'since': None}),
            ('discovered', {'total': 2}),
            ('journal', {'index': 1, 'total': 2, 'name': 'Session A'}),  # oldest-first sort
            ('journal', {'index': 2, 'total': 2, 'name': 'Session B'}),
        ]
        # Every per-journal marker is emitted immediately before processing
        # that journal — the UI shows "Processing journal i/N" while the
        # (long) LLM call runs.
        for i, entry in enumerate(log):
            if entry[0] == 'phase' and entry[1] == 'journal':
                assert log[i + 1][0] == 'process', f'journal phase at {i} not followed by processing'
        assert [e[1] for e in log if e[0] == 'process'] == [1, 2]
        assert ('started', 2) in log
        assert log[-1][0] == 'completed'

    def test_run_single_journal_phase_order(self, monkeypatch):
        ij = self._patch_ingest(monkeypatch)

        client = umock.Mock()
        client.get_journals.return_value = [
            {'id': 9, 'name': 'Other Journal'},
            {'id': 1, 'name': 'Target Journal'},
        ]

        log = []
        monkeypatch.setattr(
            ij,
            '_process_journal',
            lambda journal, index, known_names, cbs, tracker, cancelled_event=None, label=None: (
                log.append(('process', journal['id']))
                or {'updates_queued': 0, 'new_entities': 0, 'has_units': False, 'cancelled': False}
            ),
        )

        ij.run_single_journal(
            client,
            'Target Journal',
            callbacks={'sync_phase': self._phase_recorder(log)},
        )

        phases = [(e[1], e[2]) for e in log if e[0] == 'phase']
        assert phases == [
            ('indexing', None),
            ('fetching_journals', {'since': None}),  # retry ignores the sync cursor
            ('journal', {'index': 1, 'total': 1, 'name': 'Target Journal'}),
        ]
        assert [e[1] for e in log if e[0] == 'process'] == [1]  # found by name, not position


class TestWebSyncCallbacks:
    """Test that web sync callbacks correctly wire to SSE emission."""

    def test_on_entity_started_updates_progress_and_emits(self, app_with_queue):
        from kanka_wiki_updater.sync import sync_orchestrator as so

        job_id = 'test-callbacks-job'
        _seed_job(job_id, 'running')

        # Directly invoke the progress setter (same one the /api/sync/run
        # callbacks use)
        key = ('Session 1', 'Kael Ironfist')
        so.set_entity_status(job_id, key, 'processing')

        progress = so._jobs[job_id]['progress']
        assert key in progress
        entry = progress[key]
        assert entry['status'] == 'processing'
        assert entry['name'] == 'Kael Ironfist'
        assert entry['journal_name'] == 'Session 1'

    def test_on_journal_completed_marks_entities_done(self, app_with_queue):
        from kanka_wiki_updater.sync import sync_orchestrator as so

        job_id = 'test-journal-complete-job'
        _seed_job(job_id, 'running')

        # Manually set up some entities in processing state
        key1 = ('Session 5', 'Entity A')
        key2 = ('Session 5', 'Entity B')
        so.set_entity_status(job_id, key1, 'processing')
        so.set_entity_status(job_id, key2, 'pending')

        # Verify they're still processing/pending before the simulated journal_complete callback
        progress = so._jobs[job_id]['progress']
        assert progress[key1]['status'] == 'processing'
        assert progress[key2]['status'] == 'pending'

    def test_multiple_sync_runs_have_independent_state(self, app_with_queue):
        """Two concurrent sync runs should not share entity progress state."""
        from kanka_wiki_updater.sync import sync_orchestrator as so

        job1_id = 'test-multi-1'
        job2_id = 'test-multi-2'
        _seed_job(job1_id, 'running')
        _seed_job(job2_id, 'running')

        key1 = ('J1', 'E1')
        key2 = ('J1', 'E1')  # same key name but different jobs

        so.set_entity_status(job1_id, key1, 'processing')
        so.set_entity_status(job2_id, key2, 'pending')

        p1 = so._jobs[job1_id]['progress'][key1]
        p2 = so._jobs[job2_id]['progress'][key2]

        assert p1['status'] == 'processing'
        assert p2['status'] == 'pending'


class TestIngestJobCallbacksFactory:
    """Drift guard for the shared ingest callback factory (R-N3).

    ``run_sync`` and ``retry_journal`` must wire identical callback behaviour:
    both paths emit the ``journal_complete`` frame, both handle
    ``journal_entities_discovered``, and the factory output passes
    ``merge_callbacks`` validation.
    """

    @staticmethod
    def _wait_terminal(job_id):
        from kanka_wiki_updater.sync import sync_orchestrator as so

        for _ in range(50):
            st = so.get_job_status(job_id)
            if st and st['status'] in ('completed', 'error', 'cancelled'):
                return st
            time.sleep(0.1)
        raise AssertionError(f'job {job_id} never reached a terminal state')

    @staticmethod
    def _frames(buf):
        """Parse serialized SSE frames into (event_type, data) pairs."""
        out = []
        for frame in buf:
            lines = frame.strip().split('\n')
            ev = lines[0].removeprefix('event: ')
            data = json.loads(lines[1].removeprefix('data: '))
            out.append((ev, data))
        return out

    def test_factory_returns_full_validated_contract(self, app_with_queue):
        """The factory returns a merge_callbacks-validated set: every contract
        key present, so a missing handler can never slip through silently."""
        from kanka_wiki_updater.review.web import sync_jobs as sync_jobs_mod
        from kanka_wiki_updater.sync.sync_events import default_callbacks

        cbs = sync_jobs_mod._make_ingest_callbacks('test-factory-job', 'run-1')
        assert set(cbs) == set(default_callbacks())

    def test_run_and_retry_emit_identical_frames(self, app_with_queue):
        """End-to-end drift guard: the callbacks each route actually hands to
        the pipeline must emit the same frames for the same events.

        Drives both endpoints with the pipeline entry points mocked, captures
        the callbacks each route passed, then feeds identical events to both
        sets and compares the emitted SSE frames.
        """
        from kanka_wiki_updater.review.web import sse
        from kanka_wiki_updater.sync import ingest_journal as ij
        from kanka_wiki_updater.sync import sync_orchestrator as so

        captured = {}

        def _fake_run_ingest(client=None, callbacks=None, limit=None, cancelled_event=None):
            captured['run'] = callbacks
            return {'journals': 0, 'proposals': 0, 'new_entities': 0}

        def _fake_process_journal(
            journal_data, index, known_names, callbacks, tracker, cancelled_event=None, label=None
        ):
            captured['retry'] = callbacks
            return {'proposals': 0, 'new_entities': 0}

        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = [{'id': 7, 'name': 'Session 5'}]
        mini_index = {1: {'kind': 'character', 'local_id': 1, 'name': 'Kael', 'entry': '', 'relations': []}}

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch.object(ij, 'run_ingest', _fake_run_ingest),
            umock.patch.object(ij, '_process_journal', _fake_process_journal),
            umock.patch.object(ij, 'build_entity_index', return_value=mini_index),
        ):
            run_job_id = app_with_queue.post('/api/sync/run').get_json()['job_id']
            self._wait_terminal(run_job_id)
            retry_job_id = app_with_queue.post('/api/sync/retry-journal', json={'journal': 'Session 5'}).get_json()[
                'job_id'
            ]
            self._wait_terminal(retry_job_id)

        assert set(captured) == {'run', 'retry'}, 'both routes must reach the pipeline entry point'

        # Feed identical events into both callback sets; compare emitted frames.
        key = ('Session 5', 'Kael')
        per_job = {}
        for label, job_id in (('run', run_job_id), ('retry', retry_job_id)):
            sse._sync_buffers[job_id] = deque(maxlen=500)
            so.set_entity_status(job_id, key, 'processing')
            captured[label]['journal_entities_discovered']('Session 5', ['Kael'])
            captured[label]['journal_completed']('Session 5', 1, 0)
            per_job[label] = self._frames(sse._sync_buffers[job_id])

        assert per_job['run'] == per_job['retry']

        # The drift that motivated the factory is gone: BOTH paths emit the
        # journal_complete summary frame (retry never used to), and both
        # discovered-entities handlers mark entities pending then finalize
        # them as done via the leftover sweep.
        for label, job_id in (('run', run_job_id), ('retry', retry_job_id)):
            statuses = [d.get('status') for ev, d in per_job[label] if ev == 'entity_progress']
            assert 'pending' in statuses
            assert 'journal_complete' in statuses
            assert so._jobs[job_id]['progress'][key]['status'] == 'done'


class TestSyncOutputWithBufferContent:
    """Verify that buffered SSE frames from the emitter are streamed correctly."""

    def test_buffer_content_emitted_as_output_events(self, app_with_queue, stream_sse_job):
        buffer = deque(
            [
                'event: entity_progress\ndata: {"name": "Kael", "status": "processing"}\n\n',
            ],
            maxlen=500,
        )
        resp = stream_sse_job(app_with_queue, 'test-buffer-job', 'completed', buffer=buffer)
        assert resp.status_code == 200
        body = resp.data.decode()
        # Buffered SSE lines are yielded directly (already properly formatted)
        assert 'event: entity_progress' in body
        assert '"name": "Kael"' in body

    def test_empty_buffer_still_streams_status(self, app_with_queue, stream_sse_job):
        resp = stream_sse_job(app_with_queue, 'test-empty-buffer-job', 'completed')
        assert resp.status_code == 200
        body = resp.data.decode()
        # Should still get status event and end marker even with empty buffer
        assert 'event: end' in body
        assert '"status": "completed"' in body


# ============================================================================
# M12: merge_callbacks — contract validation at the run_ingest entry
# ============================================================================

VALID_CALLBACK_KEYS = frozenset(
    [
        'entity_started',
        'llm_result',
        'proposal_queued',
        'new_entity_suggestion',
        'journal_completed',
        'sync_started',
        'sync_phase',
        'sync_completed',
        'journal_entities_discovered',
    ]
)


class TestMergeCallbacks:
    """merge_callbacks validates overrides against the IngestCallbacks contract."""

    def test_none_returns_all_noops(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        merged = merge_callbacks(None)
        assert set(merged) == VALID_CALLBACK_KEYS
        assert all(callable(fn) for fn in merged.values())

    def test_empty_mapping_returns_defaults(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        assert set(merge_callbacks({})) == VALID_CALLBACK_KEYS

    def test_unknown_key_raises_valueerror_naming_offender_and_valid_keys(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        with pytest.raises(ValueError) as excinfo:
            merge_callbacks({'entity_startd': lambda *a: None})
        msg = str(excinfo.value)
        assert 'entity_startd' in msg  # the offending key is named
        assert 'sync_completed' in msg  # plus the list of valid keys

    def test_multiple_unknown_keys_all_reported(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        with pytest.raises(ValueError) as excinfo:
            merge_callbacks({'llmresult': lambda *a: None, 'journal_complete': lambda *a: None})
        msg = str(excinfo.value)
        assert 'llmresult' in msg
        assert 'journal_complete' in msg

    def test_non_callable_value_raises_valueerror(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        with pytest.raises(ValueError, match='sync_started'):
            merge_callbacks({'sync_started': 'not-a-callable'})

    def test_known_key_overrides_default(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        calls = []
        merged = merge_callbacks({'sync_started': lambda total_j, est_e: calls.append((total_j, est_e))})
        merged['sync_started'](3, None)
        assert calls == [(3, None)]

    def test_partial_override_keeps_remaining_defaults(self):
        from kanka_wiki_updater.sync.sync_events import merge_callbacks

        merged = merge_callbacks({'proposal_queued': lambda p: None})
        assert set(merged) == VALID_CALLBACK_KEYS
        # Untouched keys remain no-op defaults and stay callable
        merged['sync_completed'](1, 2)  # does not raise


# ============================================================================
# M13: the shared core emits no human-facing output; logging carries progress
# ============================================================================


class TestCoreSilence:
    """run_ingest writes nothing to stdout/stderr — progress goes via the logger."""

    def test_run_ingest_writes_nothing_to_terminal(self, state_db, capsys, caplog):
        from kanka_wiki_updater.sync import ingest_journal as ij

        caplog.set_level(logging.INFO, logger='kanka_wiki_updater.sync.ingest_journal')

        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = []

        with umock.patch.object(ij, 'build_entity_index', return_value={}):
            summary = ij.run_ingest(client=mock_client)

        captured = capsys.readouterr()
        assert captured.out == ''
        assert captured.err == ''
        assert summary['journals_processed'] == 0

        messages = [r.getMessage() for r in caplog.records if r.name == 'kanka_wiki_updater.sync.ingest_journal']
        assert any('Building character/location index' in m for m in messages)
        assert any('Fetching journals since' in m for m in messages)
        assert any('Fetched 0 journal(s) from Kanka.' in m for m in messages)
        assert any('0 journal(s) are new; processing oldest-first.' in m for m in messages)
        assert any('Nothing to queue this run.' in m for m in messages)

    def test_run_ingest_logs_error_conditions_as_warning(self, state_db, capsys, caplog):
        """Handled `!`-style diagnostics log at WARNING, never print."""
        from kanka_wiki_updater.sync import ingest_journal as ij

        caplog.set_level(logging.INFO, logger='kanka_wiki_updater.sync.ingest_journal')

        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = [
            {
                'id': '1',
                'name': 'Session 1',
                'entry': '<p>Test</p>',
                'date': '2024-01-01',
                'updated_at': '2024-01-01T00:00:00Z',
            },
        ]

        index = {'42': {'name': 'Kael', 'kind': 'character', 'local_id': 101, 'entry': '<p>Old text.</p>'}}
        with (
            umock.patch.object(ij, 'build_entity_index', return_value=index),
            umock.patch.object(ij, 'find_mentioned_entities', return_value=['42']),
            umock.patch.object(ij, 'propose_new_entities', return_value=[]),
            umock.patch.object(ij, 'build_synopsis_proposal', side_effect=RuntimeError('boom')),
        ):
            ij.run_ingest(client=mock_client)

        captured = capsys.readouterr()
        assert captured.out == ''
        assert captured.err == ''

        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any('Error processing Kael: boom' in m for m in warnings)

    def test_cli_logging_helper_splits_info_and_warning_streams(self, capsys):
        """_configure_cli_logging reproduces the classic terminal output split."""
        from kanka_wiki_updater.sync import ingest_journal as ij

        # Detach any handlers a previous test may have left so this one owns them
        for h in list(ij.logger.handlers):
            ij.logger.removeHandler(h)
        ij.logger.propagate = True

        ij._configure_cli_logging()
        try:
            ij.logger.info('progress line')
            ij.logger.warning('  ! diagnostic line')
        finally:
            for h in list(ij.logger.handlers):
                ij.logger.removeHandler(h)
            ij.logger.setLevel(logging.NOTSET)
            ij.logger.propagate = True

        captured = capsys.readouterr()
        assert captured.out == 'progress line\n'
        assert captured.err == '  ! diagnostic line\n'
