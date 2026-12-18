"""Tests for review_web.py — Flask app factory, API routes, data handling."""

import re
from unittest import mock as umock


# Reusable helper: load queue from temp file (avoids importing _load_queue which was extracted)
def _load_queue_from_file():
    """Load the current queue proposals list.

    Returns just the proposals list for backward compatibility with tests that
    index into it directly (e.g. ``queue[1]['status']``).
    """
    from kanka_wiki_updater.review.queue_manager import load_queue as _lmq

    return _lmq()['proposals']


# ── Fixtures moved to conftest.py (project-wide) ───────────────────────

# ── App factory tests ───────────────────────────────────────────────────────


class TestCreateApp:
    def test_returns_flask_app(self):
        from kanka_wiki_updater.review.web import create_app

        app = create_app()
        assert app is not None
        # Flask apps have a test_client property
        assert hasattr(app, 'test_client')


# ── API route tests ────────────────────────────────────────────────────────


class TestApiProposals:
    def test_get_proposals_returns_all(self, app_with_queue):
        """GET /api/proposals returns the full queue."""
        resp = app_with_queue.get('/api/proposals')
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2
        assert data[0]['proposal_type'] == 'new_entity'
        assert data[1]['proposal_type'] == 'update'

    def test_get_proposals_ignores_query_params(self, app_with_queue):
        """The dead status/type filters were removed (UI audit 29): params ignored."""
        resp = app_with_queue.get('/api/proposals?status=pending&type=update')
        assert resp.status_code == 200
        assert len(resp.get_json()) == 2


class TestApiTreeState:
    def test_update_tree_state_ignores_non_dict_values(self, app_with_queue):
        """A non-dict per-tab value is skipped instead of raising TypeError (UI audit 29)."""
        resp = app_with_queue.post(
            '/api/tree-state',
            json={'per_tab': {'new': 'oops', 'reviewed': {'expanded': ['pid-1']}}},
        )
        assert resp.status_code == 200
        saved = app_with_queue.get('/api/tree-state').get_json()['per_tab']
        assert 'new' not in saved
        assert saved.get('reviewed', {}).get('expanded') == ['pid-1']


class TestApiProposalStatus:
    def test_update_status_approved_all(self, app_with_queue):
        """POST /api/proposals/pid-1/status with status=approved_all sets applied."""
        import types
        from unittest import mock

        mock_client = mock.MagicMock()
        mock_client.get_relations.return_value = []

        def make_entity(name):
            return types.SimpleNamespace(name=name)

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {
                    42: {'name': 'Kael Ironfist'},
                    99: {'name': 'Vexara the Veiled'},
                },
            ),
        ):
            resp = app_with_queue.post(
                '/api/proposals/pid-1/status',
                json={'status': 'approved_all'},
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['proposal']['status'] == 'applied'

    def test_double_approve_returns_409(self, app_with_queue):
        """A second approve of the same proposal is refused (H2 idempotency).

        The in-lock re-check sees the first request's persisted 'applied'
        status and returns 409 instead of applying twice to Kanka — which
        would duplicate the entity creation. The frontend in-flight guard
        blocks same-tab re-fires; this closes two-tab / batch races.
        """
        import unittest.mock as mock

        mock_client = mock.MagicMock()
        mock_client.create_character.return_value = {'data': {'id': 999, 'entity_id': '42', 'entry': ''}}
        mock_client.get_relations.return_value = []

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch('kanka_wiki_updater.core.entity_match.build_entity_index', return_value={}),
        ):
            resp1 = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'approved_all'})
            resp2 = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'approved_all'})

        assert resp1.status_code == 200
        assert resp2.status_code == 409
        assert 'already applied' in resp2.get_json()['error']
        # Kanka written exactly once — the second request never reached apply.
        mock_client.create_character.assert_called_once()

    def test_update_status_rejected(self, app_with_queue):
        """POST /api/proposals/pid-1/status with status=rejected."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/status',
            json={'status': 'rejected'},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['proposal']['status'] == 'rejected'

    def test_update_status_unknown_id(self, app_with_queue):
        """POST /api/proposals/nope/status returns 404 (unknown IDs never match;
        the old negative-index bug — /-1/ mutating the last proposal — is gone
        because routes no longer parse integers)."""
        resp = app_with_queue.post(
            '/api/proposals/nope/status',
            json={'status': 'approved_all'},
        )
        assert resp.status_code == 404

    def test_update_status_invalid_value(self, app_with_queue):
        """POST /api/proposals/pid-1/status with bad status returns 400."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/status',
            json={'status': 'banana'},
        )
        assert resp.status_code == 400

    def test_approve_llm_error_stub_returns_409(self, app_with_queue):
        """Approving an LLM-error stub (empty proposed_entry) is rejected.

        The guard in apply_proposal must prevent the empty-string PATCH that
        would wipe the live synopsis: 409 with an actionable sync_message,
        status stays pending, no Kanka write.
        """
        from unittest import mock

        from kanka_wiki_updater.core import state

        stub = {
            'proposal_id': 'pid-0',
            'proposal_type': 'update',
            'entity_name': 'Kael Ironfist',
            'entity_kind': 'character',
            'entity_id': '42',
            'entity_local_id': 101,
            'source_journal': 'Session 13',
            'previous_entry': '<p>Live synopsis.</p>',
            'proposed_entry': '',
            'relation_changes': [],
            '_llm_error': 'Connection refused',
            'status': 'pending',
        }
        state.save_queue({'proposals': [stub], '_tree_state': {'per_tab': {}}})

        mock_client = mock.MagicMock()
        with mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'approved_all'})

        assert resp.status_code == 409
        data = resp.get_json()
        assert data['ok'] is False
        assert 'Regenerate' in data['sync_message']
        mock_client.update_entity_entry.assert_not_called()
        # Status unchanged — still pending in the DB.
        assert _load_queue_from_file()[0]['status'] == 'pending'

    def test_approve_synopsis_only_on_llm_error_stub_returns_409(self, app_with_queue):
        """The synopsis-only approve path is guarded too."""
        from unittest import mock

        from kanka_wiki_updater.core import state

        stub = {
            'proposal_id': 'pid-0',
            'proposal_type': 'update',
            'entity_name': 'Kael Ironfist',
            'entity_kind': 'character',
            'entity_id': '42',
            'entity_local_id': 101,
            'source_journal': 'Session 13',
            'previous_entry': '<p>Live synopsis.</p>',
            'proposed_entry': '   ',
            'relation_changes': [],
            '_llm_error': 'Connection refused',
            'status': 'pending',
        }
        state.save_queue({'proposals': [stub], '_tree_state': {'per_tab': {}}})

        mock_client = mock.MagicMock()
        with mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'approved_synopsis_only'})

        assert resp.status_code == 409
        mock_client.update_entity_entry.assert_not_called()
        assert _load_queue_from_file()[0]['status'] == 'pending'

    def test_retry_new_entity_with_created_id_does_not_recreate(self, app_with_queue):
        """Retrying a partially-applied new_entity must not create a second entity.

        A partial apply persists ``created_entity_id`` on the pending proposal;
        approving again must reuse that id (H2 duplicate guard) — no create_*
        call, and the proposal becomes applied.
        """
        from unittest import mock

        from kanka_wiki_updater.core import state

        proposal = {
            'proposal_id': 'pid-0',
            'proposal_type': 'new_entity',
            'entity_name': 'Newcomer',
            'suggested_type': 'character',
            'draft_entry': '<p>Draft synopsis.</p>',
            'source_journal': 'Session 14',
            'relation_changes': [],
            'status': 'pending',
            # Partial state from a previous attempt: entity exists in Kanka.
            'created_local_id': 55,
            'created_kind': 'character',
            'created_entity_id': 202,
        }
        state.save_queue({'proposals': [proposal], '_tree_state': {'per_tab': {}}})

        mock_client = mock.MagicMock()
        mock_client.get_relations.return_value = []
        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {},
            ),
        ):
            resp = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'approved_all'})

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert data['proposal']['status'] == 'applied'
        mock_client.create_character.assert_not_called()

    def test_status_persists_to_db(self, app_with_queue):
        """After approving, the SQLite queue reflects the status change."""
        import types
        from unittest import mock

        mock_client = mock.MagicMock()
        mock_client.get_relations.return_value = []

        def make_entity(name):
            return types.SimpleNamespace(name=name)

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {
                    42: {'name': 'Kael Ironfist'},
                    99: {'name': 'Vexara the Veiled'},
                },
            ),
        ):
            app_with_queue.post(
                '/api/proposals/pid-1/status',
                json={'status': 'approved_all'},
            )
        # review_web\'s _load_queue was extracted to queue_manager
        queue = _load_queue_from_file()
        assert queue[1]['status'] == 'applied'


class TestApiProposalEdit:
    def test_edit_update_synopsis(self, app_with_queue):
        """POST /api/proposals/pid-1/edit with new entry text."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/edit',
            json={'entry': '<p>Completely rewritten synopsis.</p>'},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['proposal']['proposed_entry'] == '<p>Completely rewritten synopsis.</p>'

    def test_edit_new_entity_draft(self, app_with_queue):
        """POST /api/proposals/pid-0/edit for a new entity changes draft_entry."""
        resp = app_with_queue.post(
            '/api/proposals/pid-0/edit',
            json={'entry': 'A powerful necromancer from the dark lands.'},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['proposal']['draft_entry'] == 'A powerful necromancer from the dark lands.'

    def test_edit_unknown_id_returns_404(self, app_with_queue):
        """POST /api/proposals/nope/edit returns 404."""
        resp = app_with_queue.post(
            '/api/proposals/nope/edit',
            json={'entry': 'test'},
        )
        assert resp.status_code == 404

    def test_edit_nonempty_text_clears_llm_error(self, app_with_queue):
        """Hand-entering synopsis text pops the stale _llm_error flag.

        Otherwise the apply guard would keep rejecting a proposal the user
        has just given real content to.
        """
        from kanka_wiki_updater.core import state

        queue = _load_queue_from_file()
        queue[1]['_llm_error'] = 'Connection refused'
        queue[1]['proposed_entry'] = ''
        state.save_queue({'proposals': queue})

        resp = app_with_queue.post(
            '/api/proposals/pid-1/edit',
            json={'entry': '<p>Hand-written synopsis.</p>'},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['proposal']['proposed_entry'] == '<p>Hand-written synopsis.</p>'
        assert '_llm_error' not in data['proposal']

    def test_edit_empty_text_keeps_llm_error(self, app_with_queue):
        """Clearing the text back to empty must NOT clear the error flag."""
        from kanka_wiki_updater.core import state

        queue = _load_queue_from_file()
        queue[1]['_llm_error'] = 'Connection refused'
        queue[1]['proposed_entry'] = ''
        state.save_queue({'proposals': queue})

        resp = app_with_queue.post(
            '/api/proposals/pid-1/edit',
            json={'entry': '   '},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['proposal']['_llm_error'] == 'Connection refused'


class TestApiRelations:
    def test_add_relation(self, app_with_queue):
        """POST /api/proposals/pid-1/relation with action=create."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/relation',
            json={
                'action': 'create',
                'relation': 'enemy',
                'target_name': 'Shadowmere Cult',
                'attitude': 'vengeful',
                'reason': 'They burned my village.',
            },
        )
        assert resp.status_code == 200
        data = resp.get_json()
        # Should now have 2 relations (1 original + 1 new)
        assert len(data['proposal']['relation_changes']) == 2

    def test_delete_relation(self, app_with_queue):
        """POST /api/proposals/pid-1/relation with action=delete and target."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/relation',
            json={
                'action': 'delete',
                'target_name': 'Vexara the Veiled',
            },
        )
        assert resp.status_code == 200
        data = resp.get_json()
        # Should now have 0 relations (1 was deleted)
        assert len(data['proposal']['relation_changes']) == 0

    def test_update_relation(self, app_with_queue):
        """POST /api/proposals/pid-1/relation with action=update and target."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/relation',
            json={
                'action': 'update',
                'target_name': 'Vexara the Veiled',
                'relation': 'rival',
                'attitude': 'distrust',
                'reason': 'She betrayed us at Ironhold.',
            },
        )
        assert resp.status_code == 200
        data = resp.get_json()
        rels = data['proposal']['relation_changes']
        assert len(rels) == 1
        assert rels[0]['relation'] == 'rival'
        assert rels[0]['attitude'] == 'distrust'
        assert rels[0]['reason'] == 'She betrayed us at Ironhold.'

    def test_delete_nonexistent_relation(self, app_with_queue):
        """Deleting a relation that doesn't exist returns 404."""
        resp = app_with_queue.post(
            '/api/proposals/pid-1/relation',
            json={
                'action': 'delete',
                'target_name': 'Nonexistent Person',
            },
        )
        assert resp.status_code == 404


class TestIndexPage:
    def test_index_returns_html(self, app_with_queue):
        """GET / returns HTML content."""
        resp = app_with_queue.get('/')
        assert resp.status_code == 200
        assert 'text/html' in resp.content_type


class TestApiSyncRun:
    def test_run_sync_starts_process(self, app_with_queue):
        """POST /api/sync/run registers an orchestrator job and returns job_id."""
        resp = app_with_queue.post('/api/sync/run')
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'job_id' in data
        assert data['status'] == 'running'


class TestApiSyncOutput:
    def test_output_returns_sse_content_type(self, app_with_queue):
        """GET /api/sync/output returns text/event-stream."""
        resp = app_with_queue.get('/api/sync/output?job_id=nonexistent')
        assert resp.status_code == 404


class TestSyncOutputEndFrames:
    """The SSE ``end`` frame must carry the job status so the client can
    distinguish 'job finished' from 'idle timeout while still running'."""

    @staticmethod
    def _start_fake_job(app_with_queue, job_id='sync-fake'):
        """Seed a fake running orchestrator job + SSE buffer; return (client, job_id).

        No real thread is spawned — the test drives the SSE generator
        directly against the seeded registry state.
        """
        import threading
        import time
        from collections import deque

        from kanka_wiki_updater.review.web import sse
        from kanka_wiki_updater.sync import sync_orchestrator as so

        so._jobs[job_id] = {
            'status': 'running',
            'started_at': time.time(),
            'finished_at': None,
            'progress': {},
            'error': None,
            'cancel_event': threading.Event(),
            '_registered_at': time.time(),
        }
        sse._sync_buffers[job_id] = deque()
        return app_with_queue, job_id

    def test_idle_timeout_end_frame_reports_running(self, app_with_queue, monkeypatch):
        """Idle-timeout termination emits end + {status: running, reason: idle_timeout}."""
        from kanka_wiki_updater.review.web import sse

        monkeypatch.setattr(sse, '_SSE_IDLE_TIMEOUT', 0)
        _client, job_id = self._start_fake_job(app_with_queue)

        resp = app_with_queue.get(f'/api/sync/output?job_id={job_id}')
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert 'event: end' in body
        assert '"status": "running"' in body
        assert '"reason": "idle_timeout"' in body

    def test_terminal_end_frame_reports_status(self, app_with_queue, monkeypatch):
        """Terminal termination emits status_change + end with the terminal status."""
        from kanka_wiki_updater.review.web import sse

        # Keep the idle timeout large; flip to terminal via the counter dict.
        monkeypatch.setattr(sse, '_SSE_IDLE_TIMEOUT', 60)
        _client, job_id = self._start_fake_job(app_with_queue)

        class FlakyStatusDict(dict):
            """Reports 'running' twice, then 'completed' for status reads."""

            def __init__(self, data):
                super().__init__(data)
                self._status_reads = 0

            def __getitem__(self, key):
                if key == 'status':
                    self._status_reads += 1
                    if self._status_reads > 2:
                        return 'completed'
                return super().__getitem__(key)

        from kanka_wiki_updater.sync import sync_orchestrator as so

        so._jobs[job_id] = FlakyStatusDict(so._jobs[job_id])

        resp = app_with_queue.get(f'/api/sync/output?job_id={job_id}')
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert 'event: status_change' in body
        assert '"status": "completed"' in body
        assert 'event: end' in body
        assert '"reason": "job_finished"' in body

    def test_client_disconnect_does_not_cancel_job(self, app_with_queue):
        """GeneratorExit (client disconnect) must NOT flip the job to cancelled.

        The job keeps running; a reconnecting client resumes the stream.
        Drives the SSE generator directly so the disconnect can be simulated
        deterministically (close the generator mid-stream).
        """
        from kanka_wiki_updater.review.web import sse
        from kanka_wiki_updater.sync import sync_orchestrator as so

        _client, job_id = self._start_fake_job(app_with_queue)
        sse._sync_buffers[job_id].append('event: ping\ndata: {}\n\n')

        app = app_with_queue.application
        with app.test_request_context(f'/api/sync/output?job_id={job_id}'):
            resp = app.view_functions['sync.sync_output']()
            gen = resp.response
            frame = next(gen)
            assert 'event: ping' in frame
            gen.close()  # raises GeneratorExit inside the generator

        assert so._jobs[job_id]['status'] == 'running'

    def test_status_endpoint_empty(self, app_with_queue):
        """GET /api/sync/status with no active jobs returns {active: false}."""
        resp = app_with_queue.get('/api/sync/status')
        data = resp.get_json()
        assert data['active'] is False


class TestSyncStreamProgressDedup:
    """M14: entity_progress transitions delivered through the emitter must not
    also be replayed from orchestrator progress state.

    sync_jobs.py calls BOTH set_entity_status(...) and emitter.entity_progress(...)
    for every transition, so the same transition exists twice: once as a
    serialized buffer frame, once in the orchestrator progress dict.  The
    generator drains buffer frames and marks their (journal_name, name) keys as
    seen, so the replay loop skips them — each transition is delivered exactly
    once per client.  Replay is still needed for entries set directly (tests)
    or whose frames were lost, so the recovery path must keep working.
    """

    _JOB = 'sync-dedup'

    @staticmethod
    def _seed():
        """Seed a fake running orchestrator job + SSE buffer (no thread)."""
        import threading
        import time
        from collections import deque

        from kanka_wiki_updater.review.web import sse
        from kanka_wiki_updater.sync import sync_orchestrator as so

        so._jobs[TestSyncStreamProgressDedup._JOB] = {
            'status': 'running',
            'started_at': time.time(),
            'finished_at': None,
            'progress': {},
            'error': None,
            'cancel_event': threading.Event(),
            '_registered_at': time.time(),
        }
        sse._sync_buffers[TestSyncStreamProgressDedup._JOB] = deque()
        return sse, so

    def _drive(self, app_with_queue, monkeypatch):
        """Drive the SSE generator to completion (idle timeout 0) and return
        the list of yielded frames."""
        from kanka_wiki_updater.review.web import sse

        monkeypatch.setattr(sse, '_SSE_IDLE_TIMEOUT', 0)
        app = app_with_queue.application
        with app.test_request_context(f'/api/sync/output?job_id={self._JOB}'):
            resp = app.view_functions['sync.sync_output']()
            return list(resp.response)

    @staticmethod
    def _progress_frames(frames):
        return [f for f in frames if f.startswith('event: entity_progress')]

    def test_buffered_transition_delivered_once(self, app_with_queue, monkeypatch):
        """A transition present in BOTH the buffer and orchestrator progress
        is delivered exactly once (the buffer frame wins; replay skips it)."""
        import json

        sse, so = self._seed()
        so.set_entity_status(self._JOB, ('Journal A', 'Alice'), 'done')
        payload = {'status': 'done', 'name': 'Alice', 'journal_name': 'Journal A'}
        sse._sync_buffers[self._JOB].append('event: entity_progress\ndata: ' + json.dumps(payload) + '\n\n')

        frames = self._drive(app_with_queue, monkeypatch)
        progress_frames = self._progress_frames(frames)
        assert len(progress_frames) == 1
        assert json.loads(progress_frames[0].split('data: ', 1)[1]) == payload

    def test_orchestrator_only_entry_still_replayed(self, app_with_queue, monkeypatch):
        """Recovery path preserved: a progress entry with NO buffered frame
        (direct set_entity_status call, or frame lost on a previous
        connection) is still replayed to the client."""
        import json

        _, so = self._seed()
        so.set_entity_status(self._JOB, ('Journal B', 'Bob'), 'error', error_message='boom')

        frames = self._drive(app_with_queue, monkeypatch)
        progress_frames = self._progress_frames(frames)
        assert len(progress_frames) == 1
        data = json.loads(progress_frames[0].split('data: ', 1)[1])
        assert data['name'] == 'Bob'
        assert data['journal_name'] == 'Journal B'
        assert data['error_message'] == 'boom'

    def test_progress_key_helper_ignores_other_frames(self):
        """_progress_key_from_frame marks only entity_progress frames that
        carry both name and journal_name — other frame types (and the
        journal-complete marker) yield None."""
        from kanka_wiki_updater.review.web.sse import _progress_key_from_frame

        full = 'event: entity_progress\ndata: {"name": "A", "journal_name": "J"}\n\n'
        assert _progress_key_from_frame(full) == ('J', 'A')
        assert _progress_key_from_frame('event: entity_progress\ndata: {"status": "done"}\n\n') is None
        assert _progress_key_from_frame('event: status_change\ndata: {"status": "completed"}\n\n') is None
        assert _progress_key_from_frame('event: end\ndata: {"status": "running"}\n\n') is None
        assert _progress_key_from_frame('garbage') is None


class TestSyncJobRegistry:
    """M9: sync routes share the orchestrator's single job registry."""

    @staticmethod
    def _seed_running_job(job_id='sync-running'):
        """Seed a fake running orchestrator job record (no thread)."""
        import threading
        import time

        from kanka_wiki_updater.sync import sync_orchestrator as so

        so._jobs[job_id] = {
            'status': 'running',
            'started_at': time.time(),
            'finished_at': None,
            'progress': {},
            'error': None,
            'cancel_event': threading.Event(),
            '_registered_at': time.time(),
        }
        return job_id

    def test_run_while_running_returns_409(self, app_with_queue):
        """POST /api/sync/run is rejected while any job is running."""
        self._seed_running_job()
        resp = app_with_queue.post('/api/sync/run')
        assert resp.status_code == 409
        assert 'already running' in resp.get_json()['error']

    def test_retry_while_running_returns_409(self, app_with_queue):
        """POST /api/sync/retry-journal is rejected while any job is running."""
        self._seed_running_job()
        resp = app_with_queue.post('/api/sync/retry-journal', json={'journal': 'Session 1'})
        assert resp.status_code == 409
        assert 'already running' in resp.get_json()['error']

    def test_cancel_route_signals_job_cancel_event(self, app_with_queue):
        """POST /api/sync/cancel sets the job's own event; the worker sees it."""
        import threading

        from kanka_wiki_updater.sync import sync_orchestrator as so

        job_id = so.create_job()
        started = threading.Event()
        observed = threading.Event()

        def body(cancel_event):
            started.set()
            cancel_event.wait(timeout=5)
            if cancel_event.is_set():
                observed.set()

        so.start_job(job_id, body)
        assert started.wait(timeout=2)

        resp = app_with_queue.post(f'/api/sync/cancel?job_id={job_id}')
        assert resp.status_code == 200
        assert resp.get_json() == {'ok': True, 'job_id': job_id}
        assert observed.wait(timeout=2), 'worker thread never observed the cancel event'
        assert so._jobs[job_id]['status'] == 'cancelled'

    def test_cancel_unknown_job_returns_404(self, app_with_queue):
        resp = app_with_queue.post('/api/sync/cancel?job_id=nope')
        assert resp.status_code == 404

    def test_sync_status_reports_error(self, app_with_queue):
        """GET /api/sync/status surfaces the orchestrator's stored error."""
        import threading
        import time

        from kanka_wiki_updater.sync import sync_orchestrator as so

        now = time.time()
        so._jobs['sync-err'] = {
            'status': 'error',
            'started_at': now,
            'finished_at': now,
            'progress': {},
            'error': 'RuntimeError: boom',
            'phase': {'phase': 'indexing', 'detail': None},
            'cancel_event': threading.Event(),
            '_registered_at': now,
        }
        resp = app_with_queue.get('/api/sync/status')
        data = resp.get_json()
        assert data['active'] is False
        by_id = {j['job_id']: j for j in data['jobs']}
        assert by_id['sync-err']['status'] == 'error'
        assert by_id['sync-err']['error'] == 'RuntimeError: boom'
        assert by_id['sync-err']['output_lines_count'] == 0
        # H6: the route must surface the orchestrator's phase marker so the
        # frontend poll fallback can restore the phase hint after an SSE drop.
        assert by_id['sync-err']['phase'] == {'phase': 'indexing', 'detail': None}

    def test_sync_status_active_flag(self, app_with_queue):
        """A running job reports active: true (batch-approve guard source)."""
        self._seed_running_job()
        resp = app_with_queue.get('/api/sync/status')
        data = resp.get_json()
        assert data['active'] is True
        by_id = {j['job_id']: j for j in data['jobs']}
        assert by_id['sync-running']['status'] == 'running'
        # H6: 'phase' is always present in the payload (None when unset),
        # so the frontend poll fallback never hits a missing key.
        assert 'phase' in by_id['sync-running']
        assert by_id['sync-running']['phase'] is None

    def test_retry_registers_orchestrator_job(self, app_with_queue):
        """POST /api/sync/retry-journal registers a retry-* job in the registry."""
        import time

        from kanka_wiki_updater.review.web import deps as deps_mod
        from kanka_wiki_updater.sync import sync_orchestrator as so

        # Stub client: get_journals() iterates empty -> RuntimeError
        # ('Journal not found') inside the worker thread.
        mock_client = umock.MagicMock()
        with (
            umock.patch.object(deps_mod, 'KankaClient', return_value=mock_client),
            umock.patch('kanka_wiki_updater.sync.ingest_journal.build_entity_index', return_value={}),
        ):
            resp = app_with_queue.post('/api/sync/retry-journal', json={'journal': 'Session 9'})
        assert resp.status_code == 200
        job_id = resp.get_json()['job_id']
        assert job_id.startswith('retry-')
        assert job_id in so._jobs

        # The worker must reach a terminal state quickly (stubbed deps).
        deadline = time.time() + 5
        st = None
        while time.time() < deadline:
            st = so.get_job_status(job_id)
            if st is not None and st['status'] in ('completed', 'error', 'cancelled'):
                break
            time.sleep(0.05)
        assert st is not None
        assert st['status'] == 'error'
        assert 'Journal not found' in (st['error'] or '')


class TestSyncTabHtml:
    def test_index_contains_sync_tab_button(self, app_with_queue):
        """GET / returns HTML referencing the JS that renders the Sync tab button."""
        resp = app_with_queue.get('/')
        assert resp.status_code == 200
        html = resp.data.decode()
        # The sync tab button is rendered by JavaScript (ES modules since audit item 17)
        assert '<script type="module" src="/static/js/main.js">' in html
        # Also verify the JS contains the Sync tab rendering logic
        js_resp = app_with_queue.get('/static/js/tree.js')
        assert 'Sync' in js_resp.data.decode()

    def test_index_contains_sync_output_area(self, app_with_queue):
        """GET / returns HTML referencing the JS that renders entity progress cards."""
        resp = app_with_queue.get('/')
        html = resp.data.decode()
        # The sync UI is created by JavaScript (sync.js after the module split)
        assert '<script type="module" src="/static/js/main.js">' in html
        js_resp = app_with_queue.get('/static/js/sync.js')
        js = js_resp.data.decode()
        # Entity cards are rendered with these CSS classes for the structured sync UI
        assert 'entity-card' in js and 'journal-group' in js


class TestSyncJavaScript:
    def _get_js(self, app_with_queue):
        """Helper to fetch the sync module content."""
        resp = app_with_queue.get('/static/js/sync.js')
        return resp.data.decode()

    def test_index_contains_run_sync_function(self, app_with_queue):
        """GET / returns HTML referencing JS that contains runSync function."""
        js = self._get_js(app_with_queue)
        assert 'function runSync' in js or 'runSync()' in js

    def test_index_contains_event_source_connection(self, app_with_queue):
        """JS file contains EventSource connection to sync output."""
        js = self._get_js(app_with_queue)
        assert 'EventSource' in js

    def test_sync_progress_state_tracking(self, app_with_queue):
        """Sync progress tracking uses in-memory state for entity cards."""
        js = self._get_js(app_with_queue)
        # Entity progress is tracked via syncEntities and syncJournalOrder state vars
        assert 'syncEntities' in js and 'syncJournalOrder' in js


class TestSwitchTabCancelEdit:
    def _get_js(self, app_with_queue):
        """Helper to fetch the main module content (switchTab lives there)."""
        resp = app_with_queue.get('/static/js/main.js')
        return resp.data.decode()

    def test_switch_tab_calls_cancel_edit(self, app_with_queue):
        """switchTab() calls cancelEdit() to prevent stale editor state."""
        js = self._get_js(app_with_queue)
        assert 'if (editingField) cancelEdit()' in js or 'cancelEdit();' in js

    def test_switch_tab_resets_selected_index(self, app_with_queue):
        """switchTab() resets selectedIndex to null."""
        js = self._get_js(app_with_queue)
        assert 'selectedIndex = null' in js


class TestUnsavedEditGuard:
    """Frontend source assertions for unsaved-edit protection (UI audit H3):
    every exit path confirms before discarding, the apply paths abort when
    auto-save fails, live editor text survives background re-renders, and
    closing/reloading the tab warns while edits are unsaved."""

    def _get_js(self, app_with_queue, name):
        """Fetch a frontend module's source through the Flask static route."""
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    def test_guard_helpers_defined(self, app_with_queue):
        """actions.js owns the pure guard helpers + the dirty auto-save wrapper."""
        js = self._get_js(app_with_queue, 'actions.js')
        assert 'export function hasUnsavedEdits()' in js
        assert 'export function confirmDiscardEdits(message)' in js
        assert 'async function autoSaveEditsIfDirty()' in js
        assert 'return await saveEdit();' in js  # wrapper propagates the save status

    def test_navigation_exits_gated(self, app_with_queue):
        """selectProposal + reviewNewProposals guard with the default wording;
        regenerateProposal confirms with regenerate-specific text (audit H3)."""
        js = self._get_js(app_with_queue, 'actions.js')
        assert js.count('if (!confirmDiscardEdits()) return;') == 2
        assert "confirmDiscardEdits('Regenerating will discard your unsaved edits. Continue?')" in js
        # The silent-discard auto-save call is gone from all three apply paths.
        assert 'if (state.editingField) await saveEdit();' not in js

    def test_apply_paths_abort_when_auto_save_fails(self, app_with_queue):
        """approveAll / approveSynopsisOnly / rejectCurrent abort instead of
        applying stale text when the edit POST could not complete."""
        js = self._get_js(app_with_queue, 'actions.js')
        assert js.count('await autoSaveEditsIfDirty()') == 3
        assert 'Could not save your edits' in js

    def test_tab_switch_and_edit_buttons_gated(self, app_with_queue):
        """switchTab guards before mutating; Escape and the Cancel button share
        the same confirm-discard decision."""
        js = self._get_js(app_with_queue, 'main.js')
        assert js.count('if (!confirmDiscardEdits()) return;') == 1  # switchTab
        assert js.count('if (confirmDiscardEdits()) cancelEdit();') == 2  # Escape + cancel button
        assert 'function cancelEditGuarded()' in js

    def test_editor_preserved_across_background_rerenders(self, app_with_queue):
        """renderContent keeps the live textarea value when re-rendering the
        same proposal; the editingKey identity lives in state.js."""
        js = self._get_js(app_with_queue, 'review.js')
        assert 'existingEditor && state.editingKey === editingKey' in js
        st = self._get_js(app_with_queue, 'state.js')
        assert 'editingKey: null' in st

    def test_start_edit_tracks_identity(self, app_with_queue):
        """startEdit records the 'journal::entity' key; cancelEdit clears it."""
        js = self._get_js(app_with_queue, 'actions.js')
        assert 'state.editingKey = ep ?' in js
        assert 'state.editingKey = null;' in js

    def test_beforeunload_leave_guard(self, app_with_queue):
        """Closing/reloading the tab warns while unsaved edits are pending."""
        js = self._get_js(app_with_queue, 'main.js')
        assert "window.addEventListener('beforeunload'" in js
        assert 'hasUnsavedEdits()' in js
        assert "e.returnValue = ''" in js


class TestDestructiveActionGuards:
    """Frontend source assertions for UI audit M12/M13 (fix-order item 11):
    reject and relation-delete confirm before the mutating POST, reject pairs
    its loading overlay and catches chain failures, and deleteRelation
    resolves the relation safely against a refreshed queue."""

    def _get_js(self, app_with_queue, name):
        """Fetch a frontend module's source through the Flask static route."""
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    @staticmethod
    def _fn_body(js, start_marker, end_marker):
        """Extract one function's source between two markers."""
        start = js.index(start_marker)
        end = js.index(end_marker, start)
        return js[start:end]

    def test_reject_current_confirms_before_locking(self, app_with_queue):
        """M12: r/Reject confirms with the entity name BEFORE beginApply —
        a declined confirm must not touch the apply lock."""
        js = self._get_js(app_with_queue, 'actions.js')
        body = self._fn_body(js, 'export async function rejectCurrent()', 'function _advance(')
        confirm_at = body.index("if (!confirm('Reject the proposal for")
        lock_at = body.index('if (!beginApply()) return;')
        assert confirm_at < lock_at
        assert 'p.entity_name' in body  # the confirm text names the entity

    def test_reject_current_pairs_loading_and_catches(self, app_with_queue):
        """M12: showLoading/hideLoading are paired (the old stray hide that
        could kill an unrelated overlay is gone) and the apiCall chain has
        a .catch so a throw inside .then can't become an unhandled rejection."""
        js = self._get_js(app_with_queue, 'actions.js')
        body = self._fn_body(js, 'export async function rejectCurrent()', 'function _advance(')
        assert "showLoading('Rejecting proposal...'" in body
        assert body.count('hideLoading()') == 2  # .then + .catch pair
        assert '.catch(function () {' in body

    def test_reject_current_toast_is_warning(self, app_with_queue):
        """A rejected proposal is a normal outcome — warning styling, not
        error (audit: red 'Rejected' compounded M12's misclick risk)."""
        js = self._get_js(app_with_queue, 'actions.js')
        body = self._fn_body(js, 'export async function rejectCurrent()', 'function _advance(')
        assert "showToast('Rejected', 'warning')" in body
        assert "showToast('Rejected', 'error')" not in body

    def test_delete_relation_null_guards_the_row(self, app_with_queue):
        """M13: relation_changes may shrink between render and click —
        resolve the row safely and toast instead of throwing."""
        js = self._get_js(app_with_queue, 'actions.js')
        body = self._fn_body(js, 'export async function deleteRelation(', '// ── Truncation regeneration')
        assert 'p.relation_changes && p.relation_changes[idx]' in body
        assert 'This relation no longer exists' in body
        # The unguarded dereference must stay gone.
        assert 'var rel = p.relation_changes[idx];' not in body

    def test_delete_relation_confirms_before_posting(self, app_with_queue):
        """M13: the destructive delete confirms with the row's details
        (owner -- type --> target) before the API call."""
        js = self._get_js(app_with_queue, 'actions.js')
        body = self._fn_body(js, 'export async function deleteRelation(', '// ── Truncation regeneration')
        confirm_at = body.index("if (!confirm('Delete relation")
        post_at = body.index("apiCall('/api/proposals/' + pid + '/relation'")
        assert confirm_at < post_at
        # The confirm text mirrors the relation row: relation type + target.
        assert 'rel.relation' in body
        assert 'rel.target_name' in body

    def test_keydown_ignores_os_auto_repeat(self, app_with_queue):
        """M12 hardening: held-key repeat events must not re-fire shortcuts
        (confirm spam while a native dialog is open; runaway n/p navigation)."""
        js = self._get_js(app_with_queue, 'main.js')
        assert 'if (e.repeat) return;' in js


class TestSidebarScrollPreservation:
    """renderSidebar() must preserve the sidebar list scroll position across
    re-renders (the list element is rebuilt on every render, so scrollTop
    would otherwise reset to 0 and the list would jump on every click)."""

    def _get_js(self, app_with_queue):
        """Helper to fetch the tree module content (renderSidebar lives there)."""
        resp = app_with_queue.get('/static/js/tree.js')
        return resp.data.decode()

    def test_scroll_position_captured_before_rebuild(self, app_with_queue):
        """The existing list's scrollTop is captured before replaceChildren."""
        js = self._get_js(app_with_queue)
        assert 'prevList.scrollTop' in js
        assert 'sidebar.querySelector' in js

    def test_scroll_position_restored_after_rebuild(self, app_with_queue):
        """The new list's scrollTop is restored after the sidebar is rebuilt."""
        js = self._get_js(app_with_queue)
        assert 'list.scrollTop = restoreScrollTop' in js
        # Restore must happen after the rebuild, not before.
        assert js.index('sidebar.replaceChildren(tabBar, list)') < js.index('list.scrollTop = restoreScrollTop')

    def test_tab_switch_resets_scroll_to_top(self, app_with_queue):
        """A tab change resets the scroll position instead of carrying it over."""
        js = self._get_js(app_with_queue)
        assert 'lastRenderedTab' in js
        assert 'lastRenderedTab === state.currentTab' in js


class TestSidebarExpandAutoScroll:
    """Expanding a journal group near the bottom of the sidebar renders its
    children below the fold; toggleJournalGroup must bring the group's own
    header to the top of the list viewport so the expansion is visible
    (the scroll position is otherwise preserved across the re-render)."""

    def _get_js(self, app_with_queue):
        """Helper to fetch the tree module content (the reveal helper lives there)."""
        resp = app_with_queue.get('/static/js/tree.js')
        return resp.data.decode()

    def test_expand_calls_reveal_after_render(self, app_with_queue):
        """The toggle reveals the expanded group only after renderSidebar."""
        js = self._get_js(app_with_queue)
        assert 'function revealExpandedGroup(journalName)' in js
        # Gated on the just-expanded branch (idx === -1) and ordered after the
        # re-render inside toggleJournalGroup.
        assert 'if (idx === -1) revealExpandedGroup(journalName);' in js
        toggle_idx = js.index('export function toggleJournalGroup')
        assert js.index('renderSidebar();', toggle_idx) < js.index('revealExpandedGroup(journalName);', toggle_idx)

    def test_reveal_lookup_avoids_selector_injection(self, app_with_queue):
        """The group is found by dataset comparison, not by interpolating the
        journal name into a CSS selector (names may contain quotes)."""
        js = self._get_js(app_with_queue)
        assert "querySelectorAll('.tree-journal-group')" in js
        assert 'header.dataset.journal !== journalName' in js

    def test_reveal_scroll_rules(self, app_with_queue):
        """Header to the viewport top; no-op when the children are already
        fully visible; never scroll up; clamp to the scroll range. The old
        children-aligned rules (minimum reveal / oversized head alignment)
        must be gone — they scrolled the group's own header past the top."""
        js = self._get_js(app_with_queue)
        assert 'relHeaderTop = headerRect.top - listRect.top' in js  # header geometry
        assert 'relUlBottom <= listEl.clientHeight' in js  # children visible → no jump
        assert 'var delta = relHeaderTop;' in js  # header to the viewport top
        assert 'if (delta <= 0) return;' in js  # never scroll up
        assert 'Math.min(listEl.scrollTop + delta, maxScroll)' in js  # clamped
        # Old children-aligned rules removed (they scrolled the header past).
        assert 'delta = relBottom - listEl.clientHeight' not in js
        assert 'ul.offsetHeight > listEl.clientHeight' not in js


class TestAccessibility:
    """M23 full accessibility pass — source-level assertions for the ARIA /
    keyboard markup added across the frontend modules and index.html.

    Mirrors the existing source-assertion pattern (TestNewlineEscaping): the
    rendered DOM is built by the modules themselves, so asserting on module
    source verifies the markup contract without a JS runtime.
    """

    def _get_html(self, app_with_queue):
        resp = app_with_queue.get('/')
        assert resp.status_code == 200
        return resp.data.decode()

    def _get_js(self, app_with_queue, name):
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    # ── index.html ────────────────────────────────────────

    def test_shortcut_toggle_aria_trio(self, app_with_queue):
        """#shortcutToggle exposes haspopup/controls/expanded state."""
        html = self._get_html(app_with_queue)
        tag = re.search(r'<button[^>]*id="shortcutToggle"[^>]*>', html)
        assert tag, '#shortcutToggle button not found'
        attrs = tag.group(0)
        assert 'aria-haspopup="true"' in attrs
        assert 'aria-controls="shortcutsDropdown"' in attrs
        assert 'aria-expanded="false"' in attrs

    def test_shortcuts_dropdown_group_role_and_label(self, app_with_queue):
        """The dropdown is a labelled group (aria-label needs a role to surface)."""
        html = self._get_html(app_with_queue)
        tag = re.search(r'<div[^>]*id="shortcutsDropdown"[^>]*>', html)
        assert tag, '#shortcutsDropdown not found'
        attrs = tag.group(0)
        assert 'role="group"' in attrs
        assert 'aria-label="Keyboard shortcuts"' in attrs

    def test_loading_overlay_status_role(self, app_with_queue):
        """The overlay is a status region — announced only while visible."""
        html = self._get_html(app_with_queue)
        tag = re.search(r'<div[^>]*id="loadingOverlay"[^>]*>', html)
        assert tag, '#loadingOverlay not found'
        assert 'role="status"' in tag.group(0)

    def test_sr_status_live_region(self, app_with_queue):
        """Persistent SR-only region for coarse sync announcements."""
        html = self._get_html(app_with_queue)
        assert 'id="srStatus"' in html
        assert 'class="visually-hidden"' in html
        assert 'role="status"' in html
        assert 'aria-live="polite"' in html

    # ── tree.js ───────────────────────────────────────────

    def test_tree_header_is_native_button_with_expanded(self, app_with_queue):
        """Journal header is a <button> in a row wrapper; batch-approve is a sibling."""
        js = self._get_js(app_with_queue, 'tree.js')
        assert "makeEl('button', 'tree-journal-header')" in js
        assert "makeEl('div', 'tree-journal-row')" in js
        assert "header.setAttribute('aria-expanded', isExpanded ? 'true' : 'false')" in js
        assert 'row.appendChild(batchBtn)' in js  # no nested buttons
        assert "toggleGlyph.setAttribute('aria-hidden', 'true')" in js

    def test_tree_proposal_items_are_tab_stops(self, app_with_queue):
        """Proposal <li>s are focusable and mark the selection with aria-current."""
        js = self._get_js(app_with_queue, 'tree.js')
        assert 'li.tabIndex = 0' in js
        assert "li.setAttribute('aria-current', 'true')" in js

    def test_tree_focus_restoration_around_rebuild(self, app_with_queue):
        """Focus target is captured before replaceChildren and re-focused after."""
        js = self._get_js(app_with_queue, 'tree.js')
        assert 'var prevActive = document.activeElement' in js
        assert 'refocusKind' in js
        assert js.index('var prevActive = document.activeElement') < js.index('sidebar.replaceChildren(tabBar, list)')
        assert 'headers[hi].focus()' in js
        assert 'items[ii].focus()' in js

    def test_tree_tablist_semantics_and_arrow_navigation(self, app_with_queue):
        """Tab bar is a tablist; arrows move focus between tabs (manual activation)."""
        js = self._get_js(app_with_queue, 'tree.js')
        assert "tabBar.setAttribute('role', 'tablist')" in js
        assert "tabBar.setAttribute('aria-label', 'Views')" in js
        assert "tabBtn.setAttribute('role', 'tab')" in js
        assert 'aria-selected' in js
        assert "'ArrowLeft'" in js and "'ArrowRight'" in js
        assert "contentEl.setAttribute('role', 'tabpanel')" in js
        assert "contentEl.setAttribute('aria-labelledby', 'tab-' + state.currentTab)" in js

    # ── main.js ───────────────────────────────────────────

    def test_delegated_enter_space_dispatch(self, app_with_queue):
        """Enter/Space on focusable non-buttons synthesizes a click."""
        js = self._get_js(app_with_queue, 'main.js')
        assert "if (e.key !== 'Enter' && e.key !== ' ') return;" in js
        assert 'el.click()' in js
        # Native controls must be skipped (they activate on their own).
        assert "tag === 'BUTTON'" in js

    # ── ui.js ─────────────────────────────────────────────

    def test_announce_export_and_clear_first(self, app_with_queue):
        """announce() writes into the persistent #srStatus region, clear-first."""
        js = self._get_js(app_with_queue, 'ui.js')
        assert 'export function announce(message)' in js
        assert "document.getElementById('srStatus')" in js
        assert "region.textContent = '';" in js

    def test_shortcuts_toggle_reflects_expanded_state(self, app_with_queue):
        """toggleShortcuts/hideShortcuts keep aria-expanded in sync."""
        js = self._get_js(app_with_queue, 'ui.js')
        assert "btn.setAttribute('aria-expanded', dd.classList.contains('visible') ? 'true' : 'false')" in js
        assert "btn.setAttribute('aria-expanded', 'false')" in js

    def test_completion_summary_announced(self, app_with_queue):
        """The completion banner line is announced via the live region."""
        js = self._get_js(app_with_queue, 'ui.js')
        assert 'announce(summaryText)' in js

    # ── sync.js ───────────────────────────────────────────

    def test_error_indicator_is_labeled_button(self, app_with_queue):
        """Error ⚠/✗ controls are native buttons with accessible labels."""
        js = self._get_js(app_with_queue, 'sync.js')
        assert "makeEl('button', 'error-indicator'" in js
        assert "makeEl('button', 'error-close'" in js
        assert "indicator.setAttribute('aria-label', isExpanded ? 'Hide error details' : 'Show error details')" in js
        assert "closeBtn.setAttribute('aria-label', 'Close error details')" in js

    def test_toggle_error_detail_syncs_attributes(self, app_with_queue):
        """toggleErrorDetail flips aria-expanded/aria-label after toggling."""
        js = self._get_js(app_with_queue, 'sync.js')
        assert "indicator.setAttribute('aria-expanded', nowOpen ? 'true' : 'false')" in js

    def test_close_error_returns_focus_to_indicator(self, app_with_queue):
        """Closing the detail re-focuses the indicator (close button vanishes)."""
        js = self._get_js(app_with_queue, 'sync.js')
        assert 'indicator.focus()' in js

    def test_phase_hint_announced(self, app_with_queue):
        """updateSyncPhaseHint announces the phase text it writes."""
        js = self._get_js(app_with_queue, 'sync.js')
        assert 'announce(text)' in js
        assert 'import { announce,' in js

    # ── review.js ─────────────────────────────────────────

    def test_draft_line_is_button_with_describedby(self, app_with_queue):
        """Draft line is a native button; the hint is referenced via aria-describedby."""
        js = self._get_js(app_with_queue, 'review.js')
        # M27: the draft-line inline styles moved to a .draft-line class.
        assert "makeEl('button', 'diff-line draft-line')" in js
        assert "clickHint.id = 'draftEditHint'" in js
        assert "draftLine.setAttribute('aria-describedby', 'draftEditHint')" in js

    def test_relation_and_synopsis_inputs_labeled(self, app_with_queue):
        """Placeholder-only inputs carry aria-labels."""
        js = self._get_js(app_with_queue, 'review.js')
        assert "typeInput.setAttribute('aria-label', 'Relation type for ' + displayOwner)" in js
        assert "targetInput.setAttribute('aria-label', 'Target entity for ' + displayOwner)" in js
        assert "newTarget.setAttribute('aria-label', 'Target entity name')" in js
        assert "newAction.setAttribute('aria-label', 'Relation action')" in js
        assert "newRelation.setAttribute('aria-label', 'Relation type')" in js
        assert "newAttitude.setAttribute('aria-label', 'Attitude')" in js
        assert "textarea.setAttribute('aria-label', 'Synopsis text')" in js


# Frontend ES modules (audit item 17 C2): app.js was split into domain
# modules under static/js/; content assertions concatenate them all.
JS_MODULES = (
    'main.js',
    'state.js',
    'api.js',
    'util.js',
    'diff.js',
    'ui.js',
    'datalists.js',
    'tree.js',
    'review.js',
    'actions.js',
    'sync.js',
)


class TestNewlineEscaping:
    """Frontend newline-safety guards.

    The original assertions here protected the escapeJs/escapeJsHtml string
    contexts that the delegation refactor removed, and the DOM-render refactor
    (C3) removed the rest: newline-bearing proposal data now flows through
    textContent/text nodes instead of HTML string templates. What remains to
    guard: no inline handlers come back, the dispatcher is wired, and
    newline-bearing proposals still render.
    """

    def _get_js(self, app_with_queue):
        """Helper to fetch and concatenate all frontend module files."""
        parts = []
        for name in JS_MODULES:
            resp = app_with_queue.get('/static/js/' + name)
            assert resp.status_code == 200, f'missing frontend module: {name}'
            parts.append(resp.data.decode())
        return '\n'.join(parts)

    def test_no_inline_onclick_handlers(self, app_with_queue):
        """Frontend JS renders data-action attributes instead of onclick= handlers."""
        js = self._get_js(app_with_queue)
        assert 'onclick=' not in js
        # DOM rendering (C3) wires actions via dataset.action; static template
        # handlers use literal data-action= attributes.
        assert 'dataset.action' in js or 'data-action=' in js

    def test_escape_js_removed(self, app_with_queue):
        """escapeJs existed only for onclick string contexts; it must stay gone."""
        js = self._get_js(app_with_queue)
        assert 'function escapeJs(' not in js
        assert 'escapeJs(' not in js

    def test_delegated_dispatcher_present(self, app_with_queue):
        """The document-level dispatcher reads data-action via dataset."""
        js = self._get_js(app_with_queue)
        assert "closest('[data-action]')" in js
        assert 'el.dataset' in js

    def test_proposal_with_newlines_does_not_break_html(self, tmp_path):
        """Proposals containing newlines in entity names/synopses render safely."""
        from kanka_wiki_updater.core import config, state

        queue = [
            {
                'proposal_type': 'update',
                'entity_name': 'Entity\nWith\nNewlines',
                'entity_kind': 'character',
                'source_journal': 'Session 1',
                'previous_entry': '<p>Old line1\nLine2</p>',
                'proposed_entry': '<p>New line1\nLine2</p>',
                'status': 'pending',
            }
        ]

        original_data_dir = config.DATA_DIR
        config.DATA_DIR = str(tmp_path)

        try:
            from kanka_wiki_updater.review.web import create_app

            # create_app() initialises the DB schema (db.init_db); seed the queue after.
            app = create_app()
            app.config['TESTING'] = True
            client = app.test_client()

            # Queue goes into the temp data dir (DB path derives from DATA_DIR at call time).
            state.save_queue({'proposals': queue})

            resp = client.get('/')
            assert resp.status_code == 200

            # Newline-bearing data is embedded via tojson (server-side escaped);
            # the frontend no longer builds JS string literals from it.
            for name in JS_MODULES:
                js_resp = client.get('/static/js/' + name)
                assert js_resp.status_code == 200, f'missing frontend module: {name}'
                assert 'onclick=' not in js_resp.data.decode()
        finally:
            config.DATA_DIR = original_data_dir

    def test_sse_handler_uses_typed_events(self, app_with_queue):
        """SSE handlers use typed event listeners for structured sync progress."""
        # The sync SSE lifecycle lives in sync-stream.js after the module split.
        js = app_with_queue.get('/static/js/sync-stream.js').data.decode()
        # Typed SSE events replace raw text streaming with structured data
        assert 'entity_progress' in js and 'proposal_pushed' in js


class TestInflightGuardSources:
    """Frontend guard-pattern assertions (audit item 7: in-flight guards +
    selection re-validation).

    The keyboard bypasses the loading overlay (it blocks clicks, not keys), so
    the slow apply paths share one in-flight flag, every post-await write to
    proposals[...] re-validates the selection identity first, and the sync-
    placeholder resolver dedups its fetch and renders a miss card instead of
    leaving a stale pane.
    """

    def _get_js(self, app_with_queue):
        """Helper to fetch and concatenate all frontend module files."""
        parts = []
        for name in JS_MODULES:
            resp = app_with_queue.get('/static/js/' + name)
            assert resp.status_code == 200, f'missing frontend module: {name}'
            parts.append(resp.data.decode())
        return '\n'.join(parts)

    def test_shared_guard_defined_in_state(self, app_with_queue):
        """state.js owns the shared in-flight flag + identity helper."""
        js = self._get_js(app_with_queue)
        assert 'applyInFlight: false' in js
        assert 'export function beginApply()' in js
        assert 'export function endApply()' in js
        assert 'export function findProposalIndex(proposalId)' in js

    def test_slow_apply_paths_guarded(self, app_with_queue):
        """approveAll, approveSynopsisOnly, rejectCurrent, regenerateProposal
        and the batchApproveJournal wrapper each take the shared guard."""
        js = self._get_js(app_with_queue)
        assert js.count('if (!beginApply()) return;') == 5
        assert js.count('endApply();') == 5

    def test_batch_migrated_to_shared_flag(self, app_with_queue):
        """The private _batchApproving flag is gone; batch and single paths
        mutually exclude through beginApply/endApply."""
        js = self._get_js(app_with_queue)
        assert '_batchApproving' not in js
        assert 'await _batchApproveJournal(journalName);' in js

    def test_identity_revalidation_at_write_sites(self, app_with_queue):
        """Every post-await write re-locates the proposal by stable id and
        checks it still matches the selection before writing."""
        js = self._get_js(app_with_queue)
        # 7 sites in actions.js + saveRelationEdit in review.js = 8.
        assert js.count('findProposalIndex(pid)') == 8
        # The stale positional write on the status paths must stay gone.
        assert 'proposals[state.selectedIndex] = data.proposal;' not in js

    def test_placeholder_resolver_dedup_and_miss_card(self, app_with_queue):
        """Concurrent renderContent calls skip the resolution fetch; a miss
        renders the hint card instead of a stale pane."""
        js = self._get_js(app_with_queue)
        assert 'var _resolving = false;' in js
        assert 'if (_resolving) return;' in js
        assert 'function renderResolvingCard(entityName)' in js
        assert 'waiting for sync to finish' in js

    def test_relation_form_clear_is_null_guarded(self, app_with_queue):
        """The pane may re-render mid-flight, so form clearing is null-guarded."""
        js = self._get_js(app_with_queue)
        assert "document.getElementById('newRelTarget').value = '';" not in js
        assert 'if (cEl) cEl.value' in js


class TestTreeStateSources:
    """Frontend source assertions for the fresh-DB tree-state fix.

    On a fresh DB (no saved _tree_state) per_tab is {} and the old
    getCurrentExpanded() returned a detached [] — every push (journal-header
    toggle, loadProposals auto-expand, SSE placeholder auto-expand) was lost.
    ensureTabState() now creates the entry and hands back the live array;
    sync-stream.js must reuse it for its 'new'-tab read (it targets 'new'
    regardless of the active tab, so it cannot use getCurrentExpanded()).
    sync-stream.js is not in JS_MODULES (predates the sync.js split), so this
    class fetches modules individually.
    """

    def _get_js(self, app_with_queue, name):
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    def test_get_current_expanded_delegates_to_ensure(self, app_with_queue):
        """state.js: getCurrentExpanded returns the live array via ensureTabState."""
        js = self._get_js(app_with_queue, 'state.js')
        assert 'export function ensureTabState(tab)' in js
        assert 'return ensureTabState(state.currentTab).expanded;' in js
        # The detached-fallback getter must stay gone.
        assert 'pt && Array.isArray(pt.expanded) ? pt.expanded : []' not in js

    def test_sync_stream_uses_ensure_tab_state(self, app_with_queue):
        """sync-stream.js placeholder auto-expand reuses ensureTabState('new')
        instead of its own detached [] fallback."""
        js = self._get_js(app_with_queue, 'sync-stream.js')
        assert "ensureTabState('new')" in js
        assert 'state.treeState.per_tab.new && Array.isArray' not in js


class TestSSELifecycleSources:
    """Frontend source assertions for audit item 10 (SSE lifecycle cleanup).

    sync-stream.js / sync.js are checked for the close-before-open guard,
    retry terminal-status propagation, poll-handle tracking, the deferred
    state wipe on run failure, and the retry running-sync guard.  Both
    modules are fetched individually (sync-stream.js is not in JS_MODULES).
    """

    def _get_js(self, app_with_queue, name):
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    def test_close_before_open_in_connect_sync_stream(self, app_with_queue):
        """M2: connectSyncStream closes any live previous stream (and kills
        the overflow poller) BEFORE opening a new EventSource."""
        js = self._get_js(app_with_queue, 'sync-stream.js')
        fn = js[js.index('export function connectSyncStream(jobId) {') :]
        head = fn[: fn.index('state.syncEventSource = new EventSource(')]
        assert 'state.syncEventSource.close();' in head
        assert '_clearSyncPoll();' in head

    def test_retry_finalize_propagates_terminal_status(self, app_with_queue):
        """M3: _finalizeRetry toasts per terminal status; the retry end and
        poll paths pass the job's real outcome; 'cancelled' stops the timer
        and updates the badge."""
        js = self._get_js(app_with_queue, 'sync-stream.js')
        assert 'function _finalizeRetry(status, error)' in js
        assert "showToast('Journal re-sync failed'" in js
        assert "showToast('Journal re-sync cancelled'" in js
        assert "showToast('Journal re-sync complete'" in js
        assert '_finalizeRetry(endStatus, endData.error);' in js  # end handler
        assert '_finalizeRetry(job.status, job.error);' in js  # poll fallback
        # Retry status_change terminal branch includes cancelled (the main
        # stream handler uses the `in { ... }` form, so this is unique).
        assert "data.status === 'completed' || data.status === 'error' || data.status === 'cancelled'" in js

    def test_poll_handles_tracked_and_cleared(self, app_with_queue):
        """M4: both fallback pollers store their interval handle; every
        finalize/reset path clears it; raw clearInterval stays confined to
        the two helpers."""
        js = self._get_js(app_with_queue, 'sync-stream.js')
        assert 'var _syncPollHandle = null;' in js
        assert 'var _revertPollHandle = null;' in js
        assert '_syncPollHandle = setInterval(function ()' in js
        assert '_revertPollHandle = setInterval(function ()' in js
        assert js.count('clearInterval(') == 2  # only inside _clearSyncPoll/_clearRevertPoll
        # connect head, poll start, poll terminal, _finalizeSync (sync) /
        # resetRevertUi, _finalizeRevert, poll start, poll terminal (revert).
        assert js.count('_clearSyncPoll();') == 4
        assert js.count('_clearRevertPoll();') == 4

    def test_find_status_job_exact_by_default(self, app_with_queue):
        """M4: _findStatusJob exact-matches by default; only the sync onerror
        path opts into the newest-job fallback; vanished job records
        short-circuit instead of reconnect-looping."""
        js = self._get_js(app_with_queue, 'sync-stream.js')
        assert 'function _findStatusJob(data, jobId, allowNewest)' in js
        assert js.count('_findStatusJob(data, state.currentSyncJob.job_id, true)') == 1
        assert '_findStatusJob(data, jobId, true)' not in js
        assert 'unrecoverable; give up' in js  # retry onerror -> _giveUpRetry
        assert 'unrecoverable; finalize as' in js  # revert onerror -> _finalizeRevert('error')

    def test_run_sync_wipes_state_after_start_check(self, app_with_queue):
        """M6: runSync clears the previous run's state only AFTER the start
        request succeeded — a failed start leaves the UI untouched."""
        js = self._get_js(app_with_queue, 'sync.js')
        fn = js[js.index('export async function runSync()') :]
        assert fn.index('if (!result || !result.job_id) return;') < fn.index('state.syncEntities = {};')
        assert 'Clear previous sync state only AFTER the run actually started (M6)' in js

    def test_retry_journal_guarded_against_running_sync(self, app_with_queue):
        """M7: retryJournal refuses to start a re-sync while the main sync
        is still running — before the confirm dialog."""
        js = self._get_js(app_with_queue, 'sync.js')
        retry = js[js.index('export async function retryJournal(journalName) {') :]
        retry = retry[: retry.index('// ── Sync pipeline runner')]
        assert retry.index("state.currentSyncJob.status === 'running'") < retry.index('if (!confirm(')
        assert 'wait for it to finish before re-syncing a journal' in retry


class TestStatusWithSync:
    """Tests that status update triggers sync for approved proposals."""

    def test_approve_all_triggers_sync(self, app_with_queue):
        """Approving all triggers KankaClient calls and returns sync info."""
        import unittest.mock as mock

        mock_client = mock.MagicMock()
        mock_client.create_character.return_value = {'data': {'id': 999, 'entity_id': '42', 'entry': ''}}
        mock_client.get_relations.return_value = []

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch('kanka_wiki_updater.core.entity_match.build_entity_index', return_value={}),
        ):
            resp = app_with_queue.post(
                '/api/proposals/pid-0/status',
                json={'status': 'approved_all'},
            )
            assert resp.status_code == 200
            data = resp.get_json()
            assert 'sync' in data
            assert data['ok'] is True
            assert data['proposal']['status'] == 'applied'
            assert 'Created character' in data['sync']['message']

    def test_approve_sync_failure_returns_409(self, app_with_queue):
        """When sync fails, status update returns 409 with error details."""
        import unittest.mock as mock

        mock_client = mock.MagicMock()
        mock_client.create_character.side_effect = Exception('Connection refused')

        with mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post(
                '/api/proposals/pid-0/status',
                json={'status': 'approved_all'},
            )
            assert resp.status_code == 409
            data = resp.get_json()
            assert data['sync_error'] is True
            assert 'Connection refused' in data['sync_message']

    def test_reject_does_not_trigger_sync(self, app_with_queue):
        """Rejecting a proposal does NOT call any KankaClient methods."""
        import unittest.mock as mock

        mock_client = mock.MagicMock()

        with mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post(
                '/api/proposals/pid-0/status',
                json={'status': 'rejected'},
            )
            assert resp.status_code == 200
            mock_client.create_character.assert_not_called()

    def test_approve_update_syncs_synopsis(self, app_with_queue):
        """Approving an update proposal syncs the synopsis to Kanka."""
        import unittest.mock as mock

        mock_client = mock.MagicMock()
        mock_client.get_relations.return_value = []

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {
                    42: {'name': 'Kael Ironfist'},
                    99: {'name': 'Vexara the Veiled'},
                },
            ),
        ):
            resp = app_with_queue.post(
                '/api/proposals/pid-1/status',
                json={'status': 'approved_all'},
            )
            assert resp.status_code == 200
            mock_client.update_entity_entry.assert_called_once()

    def test_approve_synopsis_only_triggers_sync(self, app_with_queue):
        """Approving synopsis-only also triggers sync (synopsis is synced)."""
        import unittest.mock as mock

        mock_client = mock.MagicMock()
        mock_client.get_relations.return_value = []

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {
                    42: {'name': 'Kael Ironfist'},
                    99: {'name': 'Vexara the Veiled'},
                },
            ),
        ):
            resp = app_with_queue.post(
                '/api/proposals/pid-1/status',
                json={'status': 'approved_synopsis_only'},
            )
            assert resp.status_code == 200
            mock_client.update_entity_entry.assert_called_once()


class TestLogAppliedBatch:
    """Verify that the approve route calls log_applied_batch."""

    def test_approve_calls_log_applied_batch(self, app_with_queue):
        """Approving a proposal should call _state.log_applied_batch once."""
        from unittest import mock as umock

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {
                    42: {'name': 'Kael Ironfist'},
                    99: {'name': 'Vexara the Veiled'},
                },
            ),
            umock.patch.object(
                __import__('kanka_wiki_updater.review.web.routes_review', fromlist=['_state'])._state,
                'log_applied_batch',
            ) as mock_log,
        ):
            resp = app_with_queue.post(
                '/api/proposals/pid-1/status',
                json={'status': 'approved_all'},
            )

        assert resp.status_code == 200
        mock_log.assert_called_once()
        # The logged entry should contain the proposal dict
        call_args = mock_log.call_args[0][0]
        assert len(call_args) == 1
        assert call_args[0]['entity_name'] == 'Kael Ironfist'

    def test_reject_does_not_call_log_applied_batch(self, app_with_queue):
        """Rejecting a proposal should NOT call log_applied_batch."""
        from unittest import mock as umock

        with (
            umock.patch.object(
                __import__('kanka_wiki_updater.review.web.routes_review', fromlist=['_state'])._state,
                'log_applied_batch',
            ) as mock_log,
        ):
            resp = app_with_queue.post(
                '/api/proposals/pid-0/status',
                json={'status': 'rejected'},
            )

        assert resp.status_code == 200
        mock_log.assert_not_called()


class TestApiProposalRegenerate:
    """Tests for the /api/proposals/<proposal_id>/regenerate endpoint."""

    def test_regenerate_clears_llm_error_flag(self, app_with_queue):
        """Successful regeneration pops the stale _llm_error flag.

        Without this, the apply guard would keep rejecting the regenerated
        proposal and the UI would keep showing the error banner.
        """
        import types as _types
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['_llm_error'] = 'Connection refused'
        queue[1]['proposed_entry'] = ''

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(id=789, name='Test', date='', created_at='', entry='<p>Old synopsis.</p>')

        mock_entity = _types.SimpleNamespace(
            id=101, entity_id='42', name='Kael Ironfist', local_id=101, entry='<p>Old synopsis.</p>', relations=[]
        )

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            mock_chat.return_value = {
                'updated_entry': '<p>Regenerated synopsis.</p>',
                'change_summary': 'Updated.',
                'relation_changes': [],
            }
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert '_llm_error' not in data['proposal']
        assert data['proposal']['proposed_entry'] == '<p>Regenerated synopsis.</p>'

    def test_regenerate_new_entity_missing_journal_id_returns_400(self, app_with_queue):
        """Regenerating a new_entity proposal without _journal_id returns 400."""
        resp = app_with_queue.post('/api/proposals/pid-0/regenerate')
        assert resp.status_code == 400
        data = resp.get_json()
        assert 'ok' not in data or not data['ok']

    def test_regenerate_unknown_id_returns_404(self, app_with_queue):
        """POST /api/proposals/nope/regenerate returns 404."""
        resp = app_with_queue.post('/api/proposals/nope/regenerate')
        assert resp.status_code == 404

    def test_regenerate_missing_journal_id_returns_400(self, app_with_queue):
        """A truncated proposal without _journal_id returns 400."""
        from unittest import mock as umock

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
        ):
            app_with_queue.post('/api/proposals/pid-1/status', json={'status': 'rejected'})

        # review_web's _load_queue was extracted to queue_manager
        queue = _load_queue_from_file()
        # Add truncated flag and _journal_id, then remove _journal_id to test missing field
        queue[1]['truncated'] = True
        queue[1]['_journal_id'] = 789
        queue[1].pop('_journal_id', None)

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        from unittest import mock as umock

        # get_journal returns None when the journal doesn't exist
        mock_client = umock.MagicMock()
        mock_client.get_journal.return_value = None

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')
        assert resp.status_code == 400

    def test_regenerate_identical_output_returns_409(self, app_with_queue):
        """Regeneration that produces identical output returns 409."""
        import types as _types
        from unittest import mock as umock

        # Set up queue with _journal_id and truncated flag
        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(id=789, name='Test', date='', created_at='', entry='<p>Old synopsis.</p>')

        mock_entity = _types.SimpleNamespace(
            id=101, entity_id='42', name='Kael Ironfist', local_id=101, entry='<p>Old synopsis.</p>', relations=[]
        )

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            # Return identical entry — no change detected
            mock_chat.return_value = {
                'updated_entry': '<p>Old synopsis.</p>',
                'change_summary': '',
                'relation_changes': [],
            }
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 409

    def test_regenerate_force_bypasses_identical_check(self, app_with_queue):
        """POST with ?force=1 returns success even when output is identical."""
        import types as _types
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(id=789, name='Test', date='', created_at='', entry='<p>Old synopsis.</p>')

        mock_entity = _types.SimpleNamespace(
            id=101, entity_id='42', name='Kael Ironfist', local_id=101, entry='<p>Old synopsis.</p>', relations=[]
        )

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            mock_chat.return_value = {
                'updated_entry': '<p>Old synopsis.</p>',
                'change_summary': '',
                'relation_changes': [],
            }
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate?force=1')

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True

    def test_regenerate_success_updates_proposal(self, app_with_queue):
        """A successful regeneration updates the proposal and clears truncated flag."""
        import types as _types
        from unittest import mock as umock

        # Set up queue with _journal_id and truncated flag
        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(id=789, name='Test', date='', created_at='', entry='<p>Old synopsis.</p>')

        mock_entity = _types.SimpleNamespace(
            id=101, entity_id='42', name='Kael Ironfist', local_id=101, entry='<p>Old synopsis.</p>', relations=[]
        )

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            # Return a different entry — change detected
            mock_chat.return_value = {
                'updated_entry': '<p>New synopsis text.</p>',
                'change_summary': 'Updated.',
                'relation_changes': [],
            }
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert data['proposal']['proposed_entry'] == '<p>New synopsis text.</p>'
        assert data['proposal'].get('truncated') is False

    def test_regenerate_injects_journal_link_when_new_info(self, app_with_queue):
        """Regeneration should inject [journal:entity_id|name] prefix when _is_new_info."""
        import types as _types
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(
            id=789, entity_id=123456, name='Session 5', date='', created_at='', entry='<p>Old synopsis.</p>'
        )

        mock_entity = _types.SimpleNamespace(
            id=101, entity_id='42', name='Kael Ironfist', local_id=101, entry='<p>Old synopsis.</p>', relations=[]
        )

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            # LLM includes journal tag directly in its output (Rule 7).
            mock_chat.return_value = {
                'updated_entry': '[journal:123456|Session 5] <p>New synopsis text.</p>',
                'change_summary': 'Added new info.',
                '_is_new_info': True,
                'relation_changes': [],
            }
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        # Journal tag from LLM output passes through as-is.
        assert '[journal:123456|<i>Session 5</i>]' in data['proposal']['proposed_entry']

    def test_regenerate_injects_journal_link_before_last_paragraph(self, app_with_queue):
        """When LLM returns multiple paragraphs, journal link goes before the last one."""
        import types as _types
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(
            id=789, entity_id=123456, name='Session 5', date='', created_at='', entry='<p>Old synopsis.</p>'
        )

        mock_entity = _types.SimpleNamespace(
            id=101, entity_id='42', name='Kael Ironfist', local_id=101, entry='<p>Old synopsis.</p>', relations=[]
        )

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            # LLM returns old content + new paragraph at end with journal tag.
            mock_chat.return_value = {
                'updated_entry': (
                    '<p>Old content here.</p>\n\n[journal:123456|Session 5] Following their adventures, '
                    '[character:9419629|Warryn] retired.'
                ),
                'change_summary': 'Added retirement info.',
                '_is_new_info': True,
                'relation_changes': [],
            }
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 200
        data = resp.get_json()
        proposed = data['proposal']['proposed_entry']
        # Journal tag from LLM output passes through as-is.
        assert '[journal:123456|<i>Session 5</i>]' in proposed
        # Old content should NOT start with a journal link.
        assert not proposed.startswith('[journal')
        assert 'Warryn' in proposed

    def test_regenerate_llm_error_returns_500(self, app_with_queue):
        """When chat_json raises (LLM connection failure), show 500 not 409."""
        import types as _types
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['truncated'] = True

        # _is_new_info=True forces a re-fetch of journals so the old-path is exercised.
        queue[1]['_journal_id'] = 789

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(
            id=789, name='Session 5', date='', created_at='', entry='<p>Old synopsis.</p>'
        )
        mock_entity = _types.SimpleNamespace(
            id=queue[1]['entity_local_id'],
            entity_id=str(queue[1]['entity_local_id']),
            name=queue[1]['entity_name'],
            local_id=queue[1]['entity_local_id'],
            entry='<p>Kael is a warrior.</p>',
            relations=[],
        )

        mock_client = umock.MagicMock()
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.return_value = [mock_entity]

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {queue[1]['entity_local_id']: {'name': queue[1]['entity_name']}},
            ),
            umock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat,
        ):
            # Simulate LLM connection failure — raises an exception.
            import requests

            mock_chat.side_effect = requests.exceptions.ConnectionError('Connection refused')
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 500
        data = resp.get_json()
        assert 'LLM call failed' in data['error']


class TestRegenerateApiErrors:
    """Graceful degradation when Kanka API calls fail during regeneration."""

    def test_regenerate_journal_fetch_fails(self, app_with_queue):
        """When _journal_id exists but journal fetch fails, return 400 not 500."""
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_client = umock.MagicMock()
        mock_client.get_journal.side_effect = Exception('Connection refused')

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate?force=1')

        assert resp.status_code == 400
        data = resp.get_json()
        assert 'Cannot fetch journal' in data['error']

    def test_regenerate_fallback_journal_fetch_fails(self, app_with_queue):
        """When _journal_id is missing and fallback journal search fails, return 400."""
        from unittest import mock as umock

        queue = _load_queue_from_file()
        # No _journal_id — triggers fallback path
        if '_journal_id' in queue[1]:
            del queue[1]['_journal_id']
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_client = umock.MagicMock()
        # No _journal_id — returns 400 early before any API call
        mock_client.get_journal.return_value = None

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate?force=1')

        assert resp.status_code == 400
        data = resp.get_json()
        assert '_journal_id' in data['error']
        """When entity fetch fails after journal is found, return 400 not 500."""
        import types as _types
        from unittest import mock as umock

        queue = _load_queue_from_file()
        queue[1]['_journal_id'] = 789
        queue[1]['truncated'] = True

        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': queue})

        mock_journal = _types.SimpleNamespace(id=789, name='Test', date='', created_at='', entry='<p>Old synopsis.</p>')

        mock_client = umock.MagicMock()
        mock_client.get_journal.return_value = mock_journal
        mock_client.fetch_by_kind.side_effect = Exception('Not found')

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate?force=1')

        assert resp.status_code == 400
        data = resp.get_json()
        assert 'Cannot contact Kanka to fetch entities' in data['error']


# ── Unit tests for synopsis_generator.regenerate_proposal() ────────────────


class TestRegenerateProposalFunction:
    """Direct unit tests for the extracted regenerate_proposal() function."""

    def _make_mock_client(self, journal=None, entities=None):
        """Build a mock KankaClient with optional journal + entity data."""
        client = umock.MagicMock()
        if journal is not None:
            client.get_journal.return_value = journal
        else:
            client.get_journal.return_value = None
        if entities is not None:
            client.fetch_by_kind.return_value = entities
        return client

    def _make_mock_journal(self, entity_id=789):
        """Build a mock journal entry."""
        from types import SimpleNamespace

        return SimpleNamespace(
            id=entity_id,
            name='Session 1',
            date='',
            created_at='',
            entry='<p>Fresh session content.</p>',
        )

    def _make_mock_entity(self, local_id=42, entity_id=99):
        """Build a mock character entity."""
        from types import SimpleNamespace

        return SimpleNamespace(
            id=local_id,
            entity_id=str(entity_id),
            name='Kael Ironfist',
            entry='<p>Old synopsis text.</p>',
        )

    def test_success_returns_ok_with_proposed_entry(self):
        """Successful regeneration returns ok=True with proposed_entry."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        mock_journal = self._make_mock_journal()
        mock_entity = self._make_mock_entity()
        client = self._make_mock_client(journal=mock_journal, entities=[mock_entity])

        # Mock build_synopsis_proposal to return a valid proposal
        with umock.patch(
            'kanka_wiki_updater.sync.synopsis_generator.build_synopsis_proposal',
            return_value={
                'proposed_entry': '<p>New synopsis.</p>',
                'change_summary': 'Updated.',
                'uncertain': [],
                'truncated': False,
            },
        ):
            result = regenerate_proposal(
                client,
                {
                    'proposal_type': 'update',
                    '_journal_id': 789,
                    'entity_local_id': 42,
                    'entity_id': 99,
                    'entity_name': 'Kael Ironfist',
                    'entity_kind': 'character',
                },
            )

        assert result['ok'] is True
        assert result['proposed_entry'] == '<p>New synopsis.</p>'
        assert result['change_summary'] == 'Updated.'
        assert result['truncated'] is False

    def test_new_entity_without_journal_id_returns_error(self):
        """A new-entity proposal without _journal_id returns an error."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        client = self._make_mock_client()
        result = regenerate_proposal(
            client,
            {
                'proposal_type': 'new_entity',
                'entity_name': 'Test Entity',
            },
        )

        assert result['ok'] is False
        assert '_journal_id' in result['error']

    def test_missing_journal_id_returns_error(self):
        """Missing _journal_id returns an error."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        client = self._make_mock_client()
        result = regenerate_proposal(
            client,
            {
                'proposal_type': 'update',
                'entity_local_id': 42,
                'entity_id': 99,
            },
        )

        assert result['ok'] is False
        assert '_journal_id' in result['error']

    def test_journal_not_found_returns_error(self):
        """get_journal returning None returns a not-found error."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        client = self._make_mock_client(journal=None)
        result = regenerate_proposal(
            client,
            {
                'proposal_type': 'update',
                '_journal_id': 789,
                'entity_local_id': 42,
                'entity_id': 99,
                'entity_name': 'Kael',
                'entity_kind': 'character',
            },
        )

        assert result['ok'] is False
        assert 'not found' in result['error'].lower()

    def test_entity_not_in_index_returns_error(self):
        """Entity with matching local_id not found returns error."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        mock_journal = self._make_mock_journal()
        # Entity has id=100, but proposal asks for local_id=42
        mock_entity = self._make_mock_entity(local_id=100)
        client = self._make_mock_client(journal=mock_journal, entities=[mock_entity])

        result = regenerate_proposal(
            client,
            {
                'proposal_type': 'update',
                '_journal_id': 789,
                'entity_local_id': 42,
                'entity_id': 99,
                'entity_name': 'Kael',
                'entity_kind': 'character',
            },
        )

        assert result['ok'] is False
        assert 'not found' in result['error'].lower()

    def test_llm_error_propagates(self):
        """LLM errors are surfaced with a clear message."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        mock_journal = self._make_mock_journal()
        mock_entity = self._make_mock_entity()
        client = self._make_mock_client(journal=mock_journal, entities=[mock_entity])

        with umock.patch(
            'kanka_wiki_updater.sync.synopsis_generator.build_synopsis_proposal',
            return_value={'_llm_error': 'Connection refused'},
        ):
            result = regenerate_proposal(
                client,
                {
                    'proposal_type': 'update',
                    '_journal_id': 789,
                    'entity_local_id': 42,
                    'entity_id': 99,
                    'entity_name': 'Kael',
                    'entity_kind': 'character',
                },
            )

        assert result['ok'] is False
        assert 'LLM call failed' in result['error']
        assert 'Connection refused' in result['error']

    def test_identical_output_returns_409_error(self):
        """No meaningful change returns an error (not forced)."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        mock_journal = self._make_mock_journal()
        mock_entity = self._make_mock_entity()
        client = self._make_mock_client(journal=mock_journal, entities=[mock_entity])

        with umock.patch(
            'kanka_wiki_updater.sync.synopsis_generator.build_synopsis_proposal',
            return_value=None,
        ):
            result = regenerate_proposal(
                client,
                {
                    'proposal_type': 'update',
                    '_journal_id': 789,
                    'entity_local_id': 42,
                    'entity_id': 99,
                    'entity_name': 'Kael',
                    'entity_kind': 'character',
                },
            )

        assert result['ok'] is False
        assert 'no meaningful change' in result['error'].lower()

    def test_force_bypasses_identical_check(self):
        """Force=True returns ok=True even when no meaningful change."""
        from kanka_wiki_updater.sync.synopsis_generator import regenerate_proposal

        mock_journal = self._make_mock_journal()
        mock_entity = self._make_mock_entity()
        client = self._make_mock_client(journal=mock_journal, entities=[mock_entity])

        with umock.patch(
            'kanka_wiki_updater.sync.synopsis_generator.build_synopsis_proposal',
            return_value=None,
        ):
            result = regenerate_proposal(
                client,
                {
                    'proposal_type': 'update',
                    '_journal_id': 789,
                    'entity_local_id': 42,
                    'entity_id': 99,
                    'entity_name': 'Kael',
                    'entity_kind': 'character',
                    'proposed_entry': '<p>Existing proposed.</p>',
                },
                force=True,
            )

        assert result['ok'] is True
        # Falls back to existing proposed_entry from queue entry
        assert result['proposed_entry'] == '<p>Existing proposed.</p>'
        assert '(forced regeneration' in result['change_summary']


# ── Known relation types API tests ────────────────────────────────


class TestKnownRelationTypesApi:
    def test_get_known_types_empty(self, app_with_queue):
        """GET /api/known-relation-types returns empty list when no types known."""
        resp = app_with_queue.get('/api/known-relation-types')
        assert resp.status_code == 200
        data = resp.get_json()
        # After seeding, defaults are populated — verify at least one default type exists
        assert len(data['types']) >= 1

    def test_add_known_type(self, app_with_queue):
        """POST /api/known-relation-types adds a type and returns ok."""
        resp = app_with_queue.post('/api/known-relation-types', json={'label': 'Blood Oath'})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert data['type'] == 'Blood Oath'

    def test_add_known_type_persists(self, app_with_queue):
        """Added type persists across requests."""
        # Add a type
        app_with_queue.post('/api/known-relation-types', json={'label': 'Ritual Partner'})
        # Fetch it back
        resp = app_with_queue.get('/api/known-relation-types')
        data = resp.get_json()
        assert 'Ritual Partner' in data['types']

    def test_add_known_type_empty_label_returns_400(self, app_with_queue):
        """POST with empty label returns 400."""
        resp = app_with_queue.post('/api/known-relation-types', json={'label': ''})
        assert resp.status_code == 400
        data = resp.get_json()
        assert 'error' in data

    def test_add_known_type_no_label_returns_400(self, app_with_queue):
        """POST with no label key returns 400."""
        resp = app_with_queue.post('/api/known-relation-types', json={})
        assert resp.status_code == 400

    def test_add_known_type_whitespace_only_returns_400(self, app_with_queue):
        """POST with whitespace-only label returns 400."""
        resp = app_with_queue.post('/api/known-relation-types', json={'label': '   '})
        assert resp.status_code == 400

    def test_get_known_types_sorted_by_frequency(self, app_with_queue):
        """Types are sorted by frequency (most popular first)."""
        # Add types multiple times to create different counts
        for _ in range(5):
            app_with_queue.post('/api/known-relation-types', json={'label': 'Ally'})
        for _ in range(1):
            app_with_queue.post('/api/known-relation-types', json={'label': 'Enemy'})

        resp = app_with_queue.get('/api/known-relation-types')
        data = resp.get_json()
        # Ally has count 5 (plus any from previous tests), Enemy has count 1
        ally_idx = data['types'].index('Ally') if 'Ally' in data['types'] else -1
        enemy_idx = data['types'].index('Enemy') if 'Enemy' in data['types'] else -1
        assert ally_idx >= 0, f"Expected 'Ally' in types but got {data['types']}"
        assert enemy_idx >= 0, f"Expected 'Enemy' in types but got {data['types']}"
        # Ally should appear before Enemy since it has higher count
        assert ally_idx < enemy_idx, 'Ally (count=5+) should come before Enemy (count=1)'
        assert data['counts']['Ally'] >= 5
        assert data['counts'].get('Enemy', 0) >= 1


# ── Journal revert API (A2 mutation retention + B2 routes) ─────────────────


class TestAppliedBatchLogging:
    def test_update_status_retains_apply_mutations(self, app_with_queue, seed_queue):
        """created_* keys written by apply_proposal survive the queue reload
        and land in the logged applied batch (regression: they used to be
        lost, making new-entity creations unrevertable)."""
        from kanka_wiki_updater.core import state as state_mod

        seed_queue(
            [
                {
                    'proposal_id': 'seed-0',
                    'proposal_type': 'new_entity',
                    'entity_name': 'New Guy',
                    'suggested_type': 'character',
                    'draft_entry': '<p>A newcomer.</p>',
                    'source_journal': 'Session 12',
                    '_journal_id': 12,
                    'status': 'pending',
                },
            ]
        )

        mock_client = umock.MagicMock()
        mock_client.create_character.return_value = {
            'data': {'id': 77, 'entity_id': 999, 'name': 'New Guy', 'entry': ''},
        }
        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/proposals/seed-0/status', json={'status': 'approved_all'})
        assert resp.status_code == 200

        batch = state_mod.get_last_applied_batch()
        assert batch is not None
        entry = batch['entries'][0]
        assert entry['created_local_id'] == 77
        assert entry['created_kind'] == 'character'
        assert entry['created_entity_id'] == 999

    def test_update_status_retains_relation_results(self, app_with_queue, seed_queue):
        """relation_results recorded by apply_proposal are carried into the
        logged batch even though the route reloads the queue in between."""
        from kanka_wiki_updater.core import state as state_mod

        seed_queue(
            [
                {
                    'proposal_id': 'seed-0',
                    'proposal_type': 'update',
                    'entity_name': 'Alice',
                    'entity_kind': 'character',
                    'entity_id': 101,
                    'entity_local_id': 1,
                    'proposed_entry': '<p>New.</p>',
                    'previous_entry': '<p>Old.</p>',
                    'source_journal': 'Session 12',
                    '_journal_id': 12,
                    'relation_changes': [],
                    'status': 'pending',
                },
            ]
        )

        def fake_apply(client, proposal, cache, apply_relations=True):
            proposal['relation_results'] = [
                {
                    'action_taken': 'created',
                    'target_id': 202,
                    'target_name': 'Bob',
                    'owner_id': 101,
                    'previous_relation': None,
                }
            ]
            return {'ok': True, 'message': 'ok', 'warnings': []}

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient'),
            umock.patch('kanka_wiki_updater.sync.sync_engine.apply_proposal', side_effect=fake_apply),
        ):
            resp = app_with_queue.post('/api/proposals/seed-0/status', json={'status': 'approved_all'})
        assert resp.status_code == 200

        batch = state_mod.get_last_applied_batch()
        assert batch['entries'][0]['relation_results'][0]['target_id'] == 202


def _journal_entry(name, local_id, journal_id, title, previous='Old text'):
    return {
        'proposal_type': 'update',
        'entity_name': name,
        'entity_kind': 'character',
        'entity_id': local_id,
        'entity_local_id': local_id,
        'previous_entry': previous,
        'source_journal': title,
        '_journal_id': journal_id,
    }


class TestRevertRoutes:
    def _post_revert_and_wait(self, app_with_queue, journal_key, mock_client, timeout=5.0):
        """POST /api/revert/journal and wait for the background job to finish.

        The route launches the revert as an orchestrator job and returns
        ``{'job_id', 'status': 'running'}`` immediately; the result dict is
        delivered on the job record (dual-delivery fallback for a dropped
        SSE stream).  Returns (post_response, terminal job status dict).
        """
        import time

        from kanka_wiki_updater.sync import sync_orchestrator as so

        with umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client):
            resp = app_with_queue.post('/api/revert/journal', json={'journal_key': journal_key})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body['status'] == 'running'
        job_id = body['job_id']
        assert job_id.startswith('revert-')

        deadline = time.time() + timeout
        st = None
        while time.time() < deadline:
            st = so.get_job_status(job_id)
            if st is not None and st['status'] in ('completed', 'error', 'cancelled'):
                break
            time.sleep(0.05)
        assert st is not None, 'job never reached a terminal state'
        assert st['status'] == 'completed', f'revert job ended as {st["status"]}: {st.get("error")}'
        return resp, st

    def test_journals_endpoint_groups_and_detects_conflicts(self, app_with_queue):
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch(
            [
                _journal_entry('Shared', 1, 101, 'Session A'),
                _journal_entry('OnlyA', 2, 101, 'Session A'),
            ]
        )
        state_mod.log_applied_batch(
            [
                _journal_entry('Shared', 1, 202, 'Session B'),
                _journal_entry('OnlyB', 3, 202, 'Session B'),
            ]
        )

        resp = app_with_queue.get('/api/revert/journals')
        assert resp.status_code == 200
        journals = resp.get_json()['journals']
        assert len(journals) == 2

        by_title = {j['title']: j for j in journals}
        assert by_title['Session A']['change_count'] == 2
        assert by_title['Session A']['batch_count'] == 1
        assert by_title['Session A']['entity_names'] == ['OnlyA', 'Shared']
        # First-touch recency: Session A is the older journal and its 'Shared'
        # touch was superseded by Session B's newer batch -> conflict. Session
        # B is the most recent journal: nothing touched its entities after it
        # -> no conflict.
        conflict_ids = {j['title']: [c['local_id'] for c in j['conflicts']] for j in journals}
        assert conflict_ids['Session A'] == ['1']
        assert conflict_ids['Session B'] == []

    def test_journals_endpoint_conflict_uses_oldest_touch(self, app_with_queue):
        """The conflict fires when another journal touched an entity AFTER
        this journal's OLDEST touch of it -- even if this journal touched it
        again later (pins min-vs-max touch ordering)."""
        from kanka_wiki_updater.core import state as state_mod

        # t1: A touches Shared. t2: B touches Shared. t3: A touches Shared again.
        state_mod.log_applied_batch([_journal_entry('Shared', 1, 101, 'Session A')])
        state_mod.log_applied_batch([_journal_entry('Shared', 1, 202, 'Session B')])
        state_mod.log_applied_batch([_journal_entry('Shared', 1, 101, 'Session A')])

        resp = app_with_queue.get('/api/revert/journals')
        by_title = {j['title']: j for j in resp.get_json()['journals']}
        # A's oldest Shared touch (t1) predates B's touch (t2) -> A conflicts.
        assert [c['local_id'] for c in by_title['Session A']['conflicts']] == ['1']
        # B's touch (t2) predates A's later touch (t3) -> B conflicts too.
        assert [c['local_id'] for c in by_title['Session B']['conflicts']] == ['1']

    def test_journals_endpoint_empty(self, app_with_queue):
        resp = app_with_queue.get('/api/revert/journals')
        assert resp.status_code == 200
        assert resp.get_json()['journals'] == []

    def test_revert_journal_endpoint_reverts_purges_and_unmarks(self, app_with_queue, seed_queue):
        from kanka_wiki_updater.core import state as state_mod

        seed_queue(
            [
                {'entity_name': 'Alice', 'status': 'applied', '_journal_id': 101, 'source_journal': 'Session A'},
                {'entity_name': 'Rejected', 'status': 'rejected', '_journal_id': 101, 'source_journal': 'Session A'},
                {'entity_name': 'Other', 'status': 'applied', '_journal_id': 202, 'source_journal': 'Session B'},
            ]
        )
        state_mod.log_applied_batch(
            [
                _journal_entry('Alice', 1, 101, 'Session A', previous='Very old'),
            ]
        )
        state_mod.mark_journal_processed(101, title='Session A')
        state_mod.mark_journal_processed(202, title='Session B')

        mock_client = umock.MagicMock()
        _, st = self._post_revert_and_wait(app_with_queue, '101', mock_client)
        data = st['result']
        assert data['failed'] == 0
        assert data['proposals_removed'] == 2
        assert data['journal_unmarked'] is True
        assert data['title'] == 'Session A'

        mock_client.update_entity_entry.assert_called_once_with('characters', 1, 'Very old')
        # Batch marked reverted
        assert state_mod.get_last_applied_batch() is None
        # All Session A proposals deleted (applied AND rejected); other
        # journal untouched; journal un-marked for re-sync.
        queue = _load_queue_from_file()
        names = [p['entity_name'] for p in queue]
        assert names == ['Other']
        assert 101 not in state_mod.get_processed_journal_ids()
        assert 202 in state_mod.get_processed_journal_ids()

    def test_revert_journal_endpoint_unknown_journal_404(self, app_with_queue):
        resp = app_with_queue.post('/api/revert/journal', json={'journal_key': 'nope'})
        assert resp.status_code == 404

    def test_revert_journal_endpoint_missing_key_400(self, app_with_queue):
        resp = app_with_queue.post('/api/revert/journal', json={})
        assert resp.status_code == 400

    def test_revert_journal_endpoint_multi_batch_newest_first(self, app_with_queue, seed_queue):
        """Two unreverted batches from one journal revert newest-first and
        both get marked."""
        from kanka_wiki_updater.core import state as state_mod

        seed_queue([{'entity_name': 'X', 'status': 'pending', '_journal_id': 101, 'source_journal': 'Session A'}])
        state_mod.log_applied_batch(
            [
                _journal_entry('Old', 1, 101, 'Session A', previous='Oldest'),
            ]
        )
        state_mod.log_applied_batch(
            [
                _journal_entry('New', 2, 101, 'Session A', previous='Newer'),
            ]
        )

        mock_client = umock.MagicMock()
        _, st = self._post_revert_and_wait(app_with_queue, '101', mock_client)
        data = st['result']
        assert len(data['reverted_batches']) == 2
        called = [c.args[1] for c in mock_client.update_entity_entry.call_args_list]
        assert called == [2, 1]
        assert state_mod.get_last_applied_batch() is None

    def test_revert_while_job_running_returns_409(self, app_with_queue):
        """POST /api/revert/journal is rejected while any sync/revert job runs.

        Validation happens before the guard (unknown journal -> 404 even with
        a job running); a journal with changes while a job runs -> 409.
        """
        import threading
        import time

        from kanka_wiki_updater.core import state as state_mod
        from kanka_wiki_updater.sync import sync_orchestrator as so

        state_mod.log_applied_batch([_journal_entry('Alice', 1, 101, 'Session A')])
        so._jobs['sync-running'] = {
            'status': 'running',
            'started_at': time.time(),
            'finished_at': None,
            'progress': {},
            'error': None,
            'cancel_event': threading.Event(),
            '_registered_at': time.time(),
        }
        try:
            # Validation first: unknown journal -> 404 even with a job running.
            resp = app_with_queue.post('/api/revert/journal', json={'journal_key': 'nope'})
            assert resp.status_code == 404
            # Known journal with changes while a job runs -> 409.
            resp = app_with_queue.post('/api/revert/journal', json={'journal_key': '101'})
            assert resp.status_code == 409
            assert 'already running' in resp.get_json()['error']
        finally:
            so._jobs.pop('sync-running', None)

    def test_revert_stream_emits_progress_and_result_frames(self, app_with_queue):
        """The revert worker streams revert_progress frames while running and a
        revert_result frame on completion (patched slow revert_journal)."""
        import json
        import threading
        import time

        from kanka_wiki_updater.cli import revert as revert_core
        from kanka_wiki_updater.core import state as state_mod
        from kanka_wiki_updater.review.web import sse
        from kanka_wiki_updater.sync import sync_orchestrator as so

        state_mod.log_applied_batch([_journal_entry('Alice', 1, 101, 'Session A')])

        started = threading.Event()
        release = threading.Event()

        def fake_revert(journal_key, client, collect=False, on_progress=None):
            if on_progress:
                on_progress(
                    'entry_start',
                    {'index': 1, 'total': 2, 'entity_name': 'Alice', 'proposal_type': 'update', 'kind': 'character'},
                )
            started.set()  # after the first emit: the frame is buffered by now
            release.wait(timeout=5)  # hold mid-revert so frames land while running
            if on_progress:
                on_progress(
                    'entry_done',
                    {
                        'index': 1,
                        'total': 2,
                        'entity_name': 'Alice',
                        'proposal_type': 'update',
                        'kind': 'character',
                        'ok': True,
                        'warnings': [],
                    },
                )
                on_progress(
                    'entry_start',
                    {'index': 2, 'total': 2, 'entity_name': 'Bob', 'proposal_type': 'update', 'kind': 'character'},
                )
                on_progress(
                    'entry_done',
                    {
                        'index': 2,
                        'total': 2,
                        'entity_name': 'Bob',
                        'proposal_type': 'update',
                        'kind': 'character',
                        'ok': True,
                        'warnings': [],
                    },
                )
            return {
                'journal_key': journal_key,
                'title': 'Session A',
                'reverted_batches': ['r1'],
                'results': [],
                'failed': 0,
                'proposals_removed': 0,
                'journal_unmarked': True,
                'warnings': [],
            }

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient'),
            umock.patch.object(revert_core, 'revert_journal', side_effect=fake_revert),
        ):
            resp = app_with_queue.post('/api/revert/journal', json={'journal_key': '101'})
            assert resp.status_code == 200
            job_id = resp.get_json()['job_id']
            assert started.wait(timeout=2), 'worker never started'

            # While the worker is mid-revert, the first progress frame is
            # already buffered — progress streams live, not just at the end.
            frames = list(sse._sync_buffers.get(job_id, []))
            assert len(frames) == 1
            assert frames[0].startswith('event: revert_progress\n')
            assert '"phase": "entry_start"' in frames[0]

            release.set()
            deadline = time.time() + 5
            st = None
            while time.time() < deadline:
                st = so.get_job_status(job_id)
                if st is not None and st['status'] in ('completed', 'error', 'cancelled'):
                    break
                time.sleep(0.05)
            assert st is not None and st['status'] == 'completed'

        frames = list(sse._sync_buffers.get(job_id, []))
        events = []
        for f in frames:
            head, data_line = f.splitlines()[:2]
            events.append((head[len('event: ') :], json.loads(data_line[len('data: ') :])))
        assert [e for e, _ in events] == ['revert_progress'] * 4 + ['revert_result']
        payloads = [d for _, d in events]
        assert [(p['phase'], p['entity_name']) for p in payloads[:4]] == [
            ('entry_start', 'Alice'),
            ('entry_done', 'Alice'),
            ('entry_start', 'Bob'),
            ('entry_done', 'Bob'),
        ]
        # Dual delivery: the result also lands on the job record.
        assert st['result']['title'] == 'Session A'


# ── Per-entity sync outcomes + regenerate endpoint ──────────────────────────


class TestSyncEntityResults:
    """GET /api/sync/entity-results and POST /api/sync/regenerate-entity."""

    def _run_regenerate(self, app_with_queue, body, journals=None, index=None, mentioned=None, llm_result=None):
        """POST /api/sync/regenerate-entity with all external deps mocked.

        Returns (response, mock of build_synopsis_proposal).
        """
        mock_client = umock.MagicMock()
        mock_client.get_journals.return_value = journals if journals is not None else []

        proposal_mock = umock.MagicMock(return_value=llm_result)
        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.review.web.routes_sync._shared_entity_index',
                return_value=(index if index is not None else {}, {}),
            ),
            umock.patch(
                'kanka_wiki_updater.sync.ingest_journal.find_mentioned_entities',
                return_value=mentioned if mentioned is not None else [],
            ),
            umock.patch('kanka_wiki_updater.sync.relation_types.RelationTypeTracker'),
            umock.patch(
                'kanka_wiki_updater.sync.synopsis_generator.build_synopsis_proposal',
                proposal_mock,
            ),
        ):
            resp = app_with_queue.post('/api/sync/regenerate-entity', json=body)
        return resp, proposal_mock

    # -- GET /api/sync/entity-results --

    def test_get_entity_results_empty(self, app_with_queue):
        resp = app_with_queue.get('/api/sync/entity-results')
        assert resp.status_code == 200
        assert resp.get_json() == {'results': []}

    def test_get_entity_results_status_filter(self, app_with_queue):
        from kanka_wiki_updater.core import state

        state.record_entity_result('J1', 'A', 'skipped')
        state.record_entity_result('J1', 'B', 'done')
        resp = app_with_queue.get('/api/sync/entity-results?status=skipped')
        data = resp.get_json()
        assert len(data['results']) == 1
        assert data['results'][0]['entity_name'] == 'A'

    # -- POST /api/sync/regenerate-entity --

    def test_regenerate_missing_params_400(self, app_with_queue):
        resp = app_with_queue.post('/api/sync/regenerate-entity', json={})
        assert resp.status_code == 400
        resp = app_with_queue.post('/api/sync/regenerate-entity', json={'journal': 'J'})
        assert resp.status_code == 400
        resp = app_with_queue.post('/api/sync/regenerate-entity', json={'entity': 'A'})
        assert resp.status_code == 400

    def test_regenerate_unknown_journal_404(self, app_with_queue):
        resp, _ = self._run_regenerate(app_with_queue, {'journal': 'Nope', 'entity': 'A'}, journals=[])
        assert resp.status_code == 404

    def test_regenerate_unknown_entity_404(self, app_with_queue):
        journal = {'id': 5, 'name': 'J', 'entry': 'text about Alice'}
        resp, mock_build = self._run_regenerate(
            app_with_queue,
            {'journal': 'J', 'entity': 'Ghost'},
            journals=[journal],
            index={1: {'name': 'Alice', 'entry': 'x'}},
        )
        assert resp.status_code == 404
        mock_build.assert_not_called()

    def test_regenerate_queued(self, app_with_queue):
        proposal = {
            'proposal_type': 'update',
            'entity_name': 'Hulda',
            'entity_kind': 'character',
            'entity_id': '1',
            'entity_local_id': 1,
            'source_journal': 'J',
            'previous_entry': 'old',
            'proposed_entry': 'new',
        }
        journal = {'id': 5, 'name': 'J', 'entry': 'Hulda was there.'}
        index = {1: {'name': 'Hulda', 'entry': 'old'}}
        resp, mock_build = self._run_regenerate(
            app_with_queue,
            {'journal': 'J', 'entity': 'Hulda'},
            journals=[journal],
            index=index,
            mentioned=[1],
            llm_result=proposal,
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert data['status'] == 'queued'
        # Gentle-force mode was requested.
        assert mock_build.call_args.kwargs['force'] is True
        # Proposal was queued for review.
        queue = _load_queue_from_file()
        assert any(p.get('entity_name') == 'Hulda' for p in queue)
        # Outcome persisted as done.
        from kanka_wiki_updater.core import state

        results = state.get_entity_results(journal_name='J')
        assert len(results) == 1
        assert results[0]['status'] == 'done'

    def test_regenerate_still_skipped(self, app_with_queue):
        journal = {'id': 5, 'name': 'J', 'entry': 'text'}
        index = {1: {'name': 'Hulda', 'entry': 'old'}}
        resp, _ = self._run_regenerate(
            app_with_queue,
            {'journal': 'J', 'entity': 'Hulda'},
            journals=[journal],
            index=index,
            mentioned=[1],
            llm_result=None,
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True
        assert data['status'] == 'skipped'
        # Nothing queued; the mock queue still holds exactly its 2 seeds.
        assert len(_load_queue_from_file()) == 2
        from kanka_wiki_updater.core import state

        results = state.get_entity_results(journal_name='J')
        assert results[0]['status'] == 'skipped'

    def test_regenerate_llm_error(self, app_with_queue):
        journal = {'id': 5, 'name': 'J', 'entry': 'text'}
        index = {1: {'name': 'Hulda', 'entry': 'old'}}
        resp, _ = self._run_regenerate(
            app_with_queue,
            {'journal': 'J', 'entity': 'Hulda'},
            journals=[journal],
            index=index,
            mentioned=[1],
            llm_result={'_llm_error': 'boom'},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is False
        assert data['status'] == 'error'
        assert data['error'] == 'boom'
        from kanka_wiki_updater.core import state

        results = state.get_entity_results(journal_name='J')
        assert results[0]['status'] == 'error'
        assert results[0]['error_message'] == 'boom'

    def test_regenerate_entity_fallback_name_match(self, app_with_queue):
        """Entity not in the mentioned list but an exact name match in the
        wiki index still resolves and regenerates."""
        proposal = {'proposal_type': 'update', 'entity_name': 'Hulda'}
        journal = {'id': 5, 'name': 'J', 'entry': 'text'}
        index = {7: {'name': 'Hulda', 'entry': 'old'}}
        resp, mock_build = self._run_regenerate(
            app_with_queue,
            {'journal': 'J', 'entity': 'Hulda'},
            journals=[journal],
            index=index,
            mentioned=[],
            llm_result=proposal,
        )
        assert resp.status_code == 200
        assert resp.get_json()['status'] == 'queued'
        # Resolved via the index fallback (local id 7).
        assert mock_build.call_args.args[0] == 7


# ── Proposal-ID addressing (R-N1) ─────────────────────────────────────────


class TestProposalIdAddressing:
    """Proposals are addressed by stable ``proposal_id``, never by position.

    Regression cover for the negative-index bug: routes used to take
    ``<int:index>`` and guard only the upper bound, so ``/-1/`` silently
    mutated the *last* proposal.
    """

    def test_relation_unknown_proposal_404(self, app_with_queue):
        resp = app_with_queue.post('/api/proposals/nope/relation', json={'action': 'create', 'target_name': 'X'})
        assert resp.status_code == 404

    def test_negative_index_status_404(self, app_with_queue):
        """/-1/status must 404 and leave the whole queue untouched."""
        resp = app_with_queue.post('/api/proposals/-1/status', json={'status': 'rejected'})
        assert resp.status_code == 404
        proposals = app_with_queue.get('/api/proposals').get_json()
        assert all(p['status'] == 'pending' for p in proposals)

    def test_negative_index_edit_404(self, app_with_queue):
        resp = app_with_queue.post('/api/proposals/-1/edit', json={'entry': '<p>pwned</p>'})
        assert resp.status_code == 404

    def test_legacy_proposal_gets_generated_id_and_is_actionable(self, app_with_queue):
        """A queue row seeded without proposal_id (legacy DB shape) gets one
        generated on first read, persisted, stable across GETs, and the
        proposal is actionable by that ID."""
        from kanka_wiki_updater.core import state as state_mod

        state_mod.save_queue(
            {
                'proposals': [
                    {
                        'proposal_type': 'update',
                        'entity_name': 'Legacy Guy',
                        'entity_kind': 'character',
                        'entity_id': 7,
                        'entity_local_id': 7,
                        'proposed_entry': '<p>New.</p>',
                        'previous_entry': '<p>Old.</p>',
                        'source_journal': 'Session 1',
                        '_journal_id': 1,
                        'relation_changes': [],
                        'status': 'pending',
                    },
                ]
            }
        )

        first = app_with_queue.get('/api/proposals').get_json()
        pid = first[0]['proposal_id']
        assert isinstance(pid, str) and len(pid) == 32
        # Stable across reloads (persisted, not regenerated).
        second = app_with_queue.get('/api/proposals').get_json()
        assert second[0]['proposal_id'] == pid

        # Actionable by the generated ID (reject needs no Kanka mocks).
        resp = app_with_queue.post(f'/api/proposals/{pid}/status', json={'status': 'rejected'})
        assert resp.status_code == 200
        assert resp.get_json()['proposal']['status'] == 'rejected'

    def test_reject_one_leaves_other_ids_unchanged(self, app_with_queue):
        before = {p['entity_name']: p['proposal_id'] for p in app_with_queue.get('/api/proposals').get_json()}
        resp = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'rejected'})
        assert resp.status_code == 200
        after = {p['entity_name']: p['proposal_id'] for p in app_with_queue.get('/api/proposals').get_json()}
        assert before == after


class TestRegenerateQueueFailureLogging:
    """Audit item 15: the regenerate route logs queue-load failures via
    logging (with traceback), not raw stderr prints."""

    def test_queue_load_failure_logs_exception(self, app_with_queue, caplog):
        import logging
        from unittest import mock as umock

        with (
            umock.patch(
                'kanka_wiki_updater.review.web.routes_review.queue_manager.load_queue',
                side_effect=RuntimeError('db locked'),
            ),
            caplog.at_level(logging.ERROR, logger='kanka_wiki_updater.review.web.routes_review'),
        ):
            resp = app_with_queue.post('/api/proposals/pid-1/regenerate')

        assert resp.status_code == 500
        assert 'REGEN: error loading queue: db locked' in caplog.text
        # logger.exception includes the traceback
        assert 'RuntimeError' in caplog.text


class TestApiEntitiesSkipLogging:
    """Audit item 15: a failing entity kind is skipped and logged via
    logging, not raw stderr prints. (Audit item 16 / M21: the skip warning
    now lives in the TTL-cached ``entity_index._entities_list`` build.)"""

    def test_failed_kind_is_skipped_and_logged(self, app_with_queue, caplog):
        import logging
        from unittest import mock as umock

        from kanka_wiki_updater.review.web import entity_index as ei

        ei._invalidate_entity_index()  # module-global cache persists across tests

        def fetch(kind):
            if kind == 'character':
                return [{'id': 1, 'name': 'Bob'}]
            raise RuntimeError('rate limited')

        mock_client = umock.MagicMock()
        mock_client.fetch_by_kind.side_effect = fetch

        with (
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            caplog.at_level(logging.WARNING, logger='kanka_wiki_updater.review.web.entity_index'),
        ):
            resp = app_with_queue.get('/api/entities')

        assert resp.status_code == 200
        assert resp.get_json()['entities'] == [{'id': 1, 'name': 'Bob'}]
        assert 'Skipping entity kind location: rate limited' in caplog.text


class TestSyncPanelIncrementalUpdates:
    """Frontend source assertions for audit item 13 (M18): the sync panel
    updates incrementally on SSE entity/phase events instead of rebuilding on
    every frame, error details use deterministic keys with persistent
    expansion state, and the remaining full rebuilds preserve scroll."""

    def _get_js(self, app_with_queue, name):
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    def test_entity_cards_built_with_deterministic_keys(self, app_with_queue):
        """buildEntityCard keys cards/indicators/close buttons by
        'journal::entity' instead of random DOM ids."""
        js = self._get_js(app_with_queue, 'sync.js')
        assert 'function buildEntityCard(ent, journalName)' in js
        assert 'card.dataset.key = key;' in js
        assert 'indicator.dataset.key = key;' in js
        assert 'closeBtn.dataset.key = key;' in js
        assert 'journalGroup.dataset.journal = journalName;' in js
        # The random-id era must stay gone.
        assert 'Math.random' not in js
        assert 'data-error-id' not in js

    def test_error_expansion_state_persists_across_renders(self, app_with_queue):
        """state.expandedErrors drives the initial display and is written by
        the toggle; close clears it."""
        st = self._get_js(app_with_queue, 'state.js')
        assert 'expandedErrors: {}' in st
        js = self._get_js(app_with_queue, 'sync.js')
        # M23: the indicator/close became buttons; the initial display still
        # reads state.expandedErrors (now via the isExpanded local).
        # M27: the show/hide mechanism moved from style.display to the hidden property.
        assert 'var isExpanded = Boolean(state.expandedErrors[key]);' in js
        assert 'detail.hidden = !isExpanded;' in js
        assert 'if (nowOpen) state.expandedErrors[key] = true;' in js
        assert 'else delete state.expandedErrors[key];' in js
        # Toggle resolves the detail via the closest card; close iterates by key.
        assert "indicator.closest('.entity-card')" in js
        assert 'cards[i].dataset.key === key' in js

    def test_entity_progress_patches_card_in_place(self, app_with_queue):
        """M18: both entity_progress handlers call the incremental patch
        hook; the patcher replaces one card and falls back to a full render
        only for structural changes."""
        stream = self._get_js(app_with_queue, 'sync-stream.js')
        assert stream.count('hooks.updateSyncEntityCard(data.journal_name, data.name);') == 2
        js = self._get_js(app_with_queue, 'sync.js')
        assert 'export function updateSyncEntityCard(journalName, entityName)' in js
        assert 'oldCard.parentNode.replaceChild(buildEntityCard(ent, journalName), oldCard);' in js
        assert 'renderSyncContent(content); // structural change' in js
        assert 'function updateCountSummary()' in js
        assert 'export function updateSyncPhaseHint()' in js

    def test_phase_hint_updated_in_place(self, app_with_queue):
        """M18: the main-stream sync_phase handler updates the hint text
        without a full rebuild; the retry stream keeps its overlay path."""
        stream = self._get_js(app_with_queue, 'sync-stream.js')
        start = stream.index("addEventListener('sync_phase'")
        phase_main = stream[start : stream.index('});', start)]
        assert 'hooks.updateSyncPhaseHint();' in phase_main
        assert 'hooks.renderSyncContent();' not in phase_main
        assert stream.count('hooks.updateSyncPhaseHint();') == 1
        # Retry stream keeps its loading-overlay phase path.
        assert 'updateLoading(undefined, syncPhaseText(state.syncPhase));' in stream

    def test_full_renders_preserve_scroll(self, app_with_queue):
        """M18: remaining full rebuilds capture/restore the progress
        container's scrollTop; both call sites route through the helper."""
        js = self._get_js(app_with_queue, 'sync.js')
        assert 'function replaceContent(content, container)' in js
        helper = js[js.index('function replaceContent(content, container)') :]
        helper = helper[: helper.index('function renderSyncContent(content) {')]
        assert 'prev.scrollTop' in helper
        assert helper.index('prev.scrollTop') < helper.index('content.replaceChildren(container)')
        assert 'container.scrollTop = prevScrollTop;' in helper
        # Both render paths (idle + main) use the helper; the raw swap only
        # lives inside it.
        assert js.count('replaceContent(content, container);') == 2
        assert js.count('content.replaceChildren(container)') == 1

    def test_dispatcher_and_hooks_wired(self, app_with_queue):
        """main.js passes the deterministic key to closeErrorDetail and
        wires the two new incremental-update hooks."""
        js = self._get_js(app_with_queue, 'main.js')
        assert 'closeErrorDetail(ds.key);' in js
        assert 'hooks.updateSyncEntityCard = updateSyncEntityCard;' in js
        assert 'hooks.updateSyncPhaseHint = updateSyncPhaseHint;' in js
        st = self._get_js(app_with_queue, 'state.js')
        assert 'updateSyncEntityCard: null' in st
        assert 'updateSyncPhaseHint: null' in st


class TestFirstPaintAnimation:
    """Frontend source assertions for audit item 13 (M19): the fadeUp
    entrance animation is scoped to first paint via an .animate-in class —
    sidebar list items and the diff container no longer replay it on every
    re-render."""

    def _get_js(self, app_with_queue, name):
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    def test_css_scopes_animation_to_animate_in_class(self, app_with_queue):
        resp = app_with_queue.get('/static/css/style.css')
        assert resp.status_code == 200
        css = resp.data.decode()
        assert '@keyframes fadeUp' in css
        assert '.proposal-item.animate-in { animation: fadeUp .2s ease both; }' in css
        assert '.diff-container.animate-in { animation: fadeUp .25s ease both; }' in css
        # The bare-selector animation rules must stay gone (the base
        # .proposal-item / .diff-container layout rules are unaffected).
        assert '.proposal-item    { animation' not in css
        assert '.diff-container   { animation' not in css

    def test_sidebar_animation_first_paint_only(self, app_with_queue):
        js = self._get_js(app_with_queue, 'tree.js')
        assert 'var _firstSidebarPaint = false;' in js
        assert "(_firstSidebarPaint ? '' : ' animate-in')" in js
        # The flag flips after the sidebar is rebuilt (end of renderSidebar).
        assert js.index('sidebar.replaceChildren(tabBar, list)') < js.index('_firstSidebarPaint = true;')

    def test_diff_animation_first_paint_only(self, app_with_queue):
        js = self._get_js(app_with_queue, 'review.js')
        assert 'var _firstDiffPaint = false;' in js
        assert "makeEl('div', 'diff-container' + (_firstDiffPaint ? '' : ' animate-in'))" in js
        # The flag flips at the diff-container build site — early-return
        # paths (empty state, other tabs) produce no container and keep it false.
        assert js.index("var diffContainer = makeEl('div', 'diff-container'") < js.index('_firstDiffPaint = true;')


class TestAuditFollowupSources:
    """Frontend source assertions for UI-audit follow-ups 17, 19-21.

    17: the five async-wired action-bar buttons disable while in flight
        (wireInFlight) — the mouse path gets the in-flight feedback the
        keyboard path gets from beginApply; the synchronous buttons stay
        plain listeners.
    19: the SSE placeholder-journal patcher (patchPlaceholderJournals) scans
        ALL name matches and never clobbers a resolved placeholder.
    20: the sync-cancel POST is silent via apiCall's callOpts — a failed
        best-effort cancel must not pop a red error toast over the
        optimistic cancelled state; the dead .catch chain is gone.
    21: n/p shortcuts handle indexOf's -1 explicitly (mail-client style:
        nothing selected → n picks the first visible, p the last); the dead
        `pos !== null` comparisons are gone.

    sync-stream.js is not in JS_MODULES (predates the sync.js split), so
    modules are fetched individually.
    """

    def _get_js(self, app_with_queue, name):
        resp = app_with_queue.get('/static/js/' + name)
        assert resp.status_code == 200, f'missing frontend module: {name}'
        return resp.data.decode()

    def test_actionbar_buttons_disable_in_flight(self, app_with_queue):
        """Item 17: async-wired buttons get the in-flight disable wrapper."""
        js = self._get_js(app_with_queue, 'main.js')
        assert 'function wireInFlight(el, fn)' in js
        assert 'el.disabled = true;' in js
        assert 'Promise.resolve(fn()).finally(function () {' in js
        # The five async-wired buttons carry the in-flight flag.
        for entry in (
            "['saveEditBtn', saveEdit, true]",
            "['approveBtn', approveAll, true]",
            "['approveSynopsisBtn', approveSynopsisOnly, true]",
            "['regenerateBtn', regenerateProposal, true]",
            "['rejectBtn', rejectCurrent, true]",
        ):
            assert entry in js, f'missing in-flight wiring: {entry}'
        # The synchronous buttons stay plain listeners (no request to guard).
        assert "['cancelEditBtn', cancelEditGuarded]," in js
        assert "['shortcutToggle', toggleShortcuts]," in js

    def test_placeholder_patcher_scans_all_and_never_clobbers(self, app_with_queue):
        """Item 19: the extracted patcher fixes every unresolved placeholder
        and leaves resolved ones alone; the old early-break loop is gone."""
        js = self._get_js(app_with_queue, 'sync-stream.js')
        assert 'export function patchPlaceholderJournals(name, journalName)' in js
        assert 'patchPlaceholderJournals(data.name, data.journal_name);' in js
        assert "if (proposals[pi].source_journal !== 'Syncing...') continue;" in js
        # The old first-match-only early break must stay gone.
        assert 'if (proposals[pi].source_journal === data.journal_name) break;' not in js

    def test_cancel_call_is_silent(self, app_with_queue):
        """Item 20: apiCall grew a callOpts.silent option and the cancel POST
        uses it instead of a dead .catch chain."""
        api = self._get_js(app_with_queue, 'api.js')
        assert 'export async function apiCall(url, method, body, callOpts)' in api
        assert "if (!(callOpts && callOpts.silent)) showToast('Error: ' + e.message, 'error');" in api
        sync = self._get_js(app_with_queue, 'sync.js')
        assert (
            "apiCall('/api/sync/cancel?job_id=' + encodeURIComponent(jobId), 'POST', undefined, { silent: true });"
            in sync
        )
        # The dead .catch chain on the cancel call must stay gone.
        assert "apiCall('/api/sync/cancel?job_id=' + encodeURIComponent(jobId), 'POST').catch" not in sync

    def test_np_shortcuts_handle_minus_one(self, app_with_queue):
        """Item 21: n/p share one moveSelection helper with explicit -1
        handling; the dead !== null checks are gone."""
        js = self._get_js(app_with_queue, 'main.js')
        assert 'function moveSelection(step)' in js
        assert 'if (visible.length === 0) return;' in js
        assert 'if (pos === -1) {' in js
        assert 'moveSelection(1);' in js
        assert 'moveSelection(-1);' in js
        # indexOf never returns null — the old dead checks must stay gone.
        assert 'pos !== null' not in js
        assert 'pos2 !== null' not in js


class TestSecurityHeaders:
    """Item 35: localhost hardening — Host allowlist + security headers."""

    def test_security_headers_present_on_index(self, app_with_queue):
        resp = app_with_queue.get('/')
        assert resp.status_code == 200
        assert resp.headers['X-Frame-Options'] == 'DENY'
        assert resp.headers['X-Content-Type-Options'] == 'nosniff'
        csp = resp.headers['Content-Security-Policy']
        assert "script-src 'self' 'unsafe-inline'" in csp
        assert "style-src 'self'" in csp
        assert "connect-src 'self'" in csp
        assert "img-src 'self' data:" in csp
        assert "frame-ancestors 'none'" in csp
        assert "base-uri 'none'" in csp

    def test_security_headers_present_on_api(self, app_with_queue):
        resp = app_with_queue.get('/api/proposals')
        assert resp.status_code == 200
        assert resp.headers['X-Frame-Options'] == 'DENY'
        assert resp.headers['X-Content-Type-Options'] == 'nosniff'
        assert 'Content-Security-Policy' in resp.headers

    def test_evil_host_rejected(self, app_with_queue):
        """DNS-rebinding defense: a foreign Host header gets 403."""
        resp = app_with_queue.get('/', headers={'Host': 'evil.example'})
        assert resp.status_code == 403

    def test_localhost_and_loopback_allowed(self, app_with_queue):
        """Port-agnostic allowlist: localhost and 127.0.0.1 pass with or without port."""
        for host in ('localhost', 'localhost:5555', '127.0.0.1', '127.0.0.1:5555'):
            resp = app_with_queue.get('/', headers={'Host': host})
            assert resp.status_code == 200, f'expected 200 for Host: {host}'

    def test_sse_route_still_streams(self, app_with_queue):
        """The EventSource sync route must not be broken by the headers hook."""
        resp = app_with_queue.get('/api/sync/output?job_id=nonexistent')
        # Unknown job → 404 (route logic untouched), but headers still applied.
        assert resp.status_code == 404
        assert resp.headers['X-Frame-Options'] == 'DENY'
