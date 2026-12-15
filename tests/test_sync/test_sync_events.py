"""Tests for review_web SSE event schema, helpers, and entity progress state.

Covers:
- ``_SSECallbackEmitter`` produces valid SSE frames (U1)
- Entity progress state creation/updates are thread-safe (U1)
- Event type constants are defined correctly (U1)
- ``get_entity_progress`` / ``set_entity_status`` handle edge cases (U1)
"""

import json
import threading

import pytest

# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def rw():
    """Import review_web fresh for each test."""
    import kanka_wiki_updater.review.web as rw_mod
    from kanka_wiki_updater.review.web import sse as sse_mod

    yield rw_mod
    # Reset module-level state between tests
    sse_mod._sync_buffers.clear()


@pytest.fixture
def so():
    """Import sync_orchestrator fresh for each test."""
    from kanka_wiki_updater.sync import sync_orchestrator as so_mod

    yield so_mod
    # Reset orchestrator state between tests
    so_mod._jobs.clear()


# ── Event type constant checks (U1) ────────────────────────────────────────


class TestEventConstants:
    """Verify event type constants match the schema used in SSE output."""

    def test_entity_progress_constant(self, rw):
        assert rw.EVENT_ENTITY_PROGRESS == 'entity_progress'

    def test_proposal_pushed_constant(self, rw):
        assert rw.EVENT_PROPOSAL_PUSHED == 'proposal_pushed'

    def test_status_change_constant(self, rw):
        assert rw.EVENT_STATUS_CHANGE == 'status_change'

    def test_sync_start_constant(self, rw):
        assert rw.EVENT_SYNC_START == 'sync_start'

    def test_sync_complete_constant(self, rw):
        assert rw.EVENT_SYNC_COMPLETE == 'sync_complete'


class TestEntityStatuses:
    """Verify accepted entity progress statuses."""

    def test_all_statuses_defined(self, rw):
        expected = ('pending', 'processing', 'done', 'skipped', 'error')
        assert expected == rw.ENTITY_STATUSES

    def test_no_duplicate_statuses(self, rw):
        assert len(rw.ENTITY_STATUSES) == len(set(rw.ENTITY_STATUSES))


# ── SSE frame serialization tests (U1) ─────────────────────────────────────


class TestEmitSSE:
    """Unit tests for SSE frame serialization via _SSECallbackEmitter."""

    def _emit_frame(self, event_type, data, job_id='emit-test'):
        """Emit one event through the emitter; return the single buffered frame."""
        from kanka_wiki_updater.review.web.sse import _SSECallbackEmitter, _sync_buffers

        _SSECallbackEmitter(job_id).emit(event_type, data)
        frames = list(_sync_buffers[job_id])
        assert len(frames) == 1
        return frames[0]

    def test_emits_correct_format(self, rw):
        frame = self._emit_frame('entity_progress', {'name': 'Kael'})
        lines = frame.split('\n')
        assert lines[0] == 'event: entity_progress'
        assert lines[1].startswith('data: ')

    def test_json_escaped_data(self, rw):
        data = {'text': 'line with "quotes" and \\backslash'}
        frame = self._emit_frame('status_change', data)
        parsed = json.loads(frame.split('\n')[1][6:])  # strip 'data: '
        assert parsed['text'] == data['text']

    def test_empty_dict_payload(self, rw):
        frame = self._emit_frame('sync_start', {})
        parts = frame.strip().split('\n')
        assert len(parts) == 2
        assert json.loads(parts[1][6:]) == {}

    def test_list_payload(self, rw):
        data = [{'status': 'running'}, {'count': 3}]
        frame = self._emit_frame('sync_complete', data)
        parsed = json.loads(frame.split('\n')[1][6:])
        assert parsed == data

    def test_ensures_ascii_false_preserves_unicode(self, rw):
        """ensure_ascii=False means unicode chars pass through."""
        data = {'name': 'Ñoño'}
        frame = self._emit_frame('entity_progress', data)
        # Should contain the raw unicode character, not \\u00d1
        assert 'Ñoño' in frame

    def test_trailing_double_newline(self, rw):
        """Each SSE frame must end with an empty line (\\n\\n)."""
        frame = self._emit_frame('entity_progress', {})
        assert frame.endswith('\n\n')


# ── get_entity_progress() tests (U1) ──────────────────────────────────────


class TestGetEntityProgress:
    """Tests for the per-job entity progress accessor (from sync_orchestrator)."""

    def test_returns_none_for_unknown_job(self, so):
        result = so.get_entity_progress('nonexistent')
        assert result is None

    def test_creates_progress_dict_on_first_call(self, so):
        job_id = 'sync-1'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        progress = so.get_entity_progress(job_id)
        assert isinstance(progress, dict)
        # The job now owns a progress dict; the accessor returns a snapshot copy
        # rather than the live stored object, so external reads can't race
        # mutations made by the ingest thread.
        assert so._jobs[job_id].get('progress') == progress
        assert so._jobs[job_id].get('progress') is not progress

    def test_returns_existing_progress(self, so):
        job_id = 'sync-2'
        with so._lock:
            so._jobs[job_id] = {'status': 'running', 'progress': {'existing': True}}
        result = so.get_entity_progress(job_id)
        assert result == {'existing': True}

    def test_multiple_jobs_have_independent_progress(self, so):
        for i in range(3):
            job_id = f'sync-{i}'
            with so._lock:
                so._jobs[job_id] = {'status': 'running'}

        assert so.get_entity_progress('sync-0') is not so.get_entity_progress('sync-1')


# ── set_entity_status() tests (U1) ─────────────────────────────────────────


class TestSetEntityStatus:
    """Tests for entity progress entry creation and updates (from sync_orchestrator)."""

    def test_creates_entry_on_first_set(self, so):
        job_id = 'sync-3'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        key = ('Session 1', 'Kael Ironfist')
        so.set_entity_status(job_id, key, 'processing')

        progress = so.get_entity_progress(job_id)
        entry = progress[key]
        assert entry['name'] == 'Kael Ironfist'
        assert entry['journal_name'] == 'Session 1'
        assert entry['status'] == 'processing'

    def test_updates_existing_entry(self, so):
        job_id = 'sync-4'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        key = ('Session 2', 'Vexara')
        so.set_entity_status(job_id, key, 'pending')
        so.set_entity_status(job_id, key, 'processing')

        entry = so._jobs[job_id]['progress'][key]
        assert entry['status'] == 'processing'
        # Name and journal_name should be preserved
        assert entry['name'] == 'Vexara'
        assert entry['journal_name'] == 'Session 2'

    def test_extra_fields_merged(self, so):
        job_id = 'sync-5'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        key = ('Session 3', 'Warryn')
        so.set_entity_status(
            job_id,
            key,
            'error',
            error_message='LLM timeout',
            source_journal_url='https://kanka.io/journal/12345',
        )

        entry = so._jobs[job_id]['progress'][key]
        assert entry['status'] == 'error'
        assert entry['error_message'] == 'LLM timeout'
        assert entry['source_journal_url'] == 'https://kanka.io/journal/12345'

    def test_none_extra_fields_ignored(self, so):
        job_id = 'sync-6'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        key = ('Session 4', 'Test')
        so.set_entity_status(job_id, key, 'done', error_message=None)

        entry = so._jobs[job_id]['progress'][key]
        assert 'error_message' not in entry

    def test_invalid_status_raises(self, so):
        job_id = 'sync-7'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        key = ('Session 5', 'Bad')
        with pytest.raises(ValueError, match='Invalid entity status'):
            so.set_entity_status(job_id, key, 'unknown')

    def test_unknown_job_is_safe_noop(self, so):
        """Calling set_entity_status for a nonexistent job should not crash."""
        so.set_entity_status('nonexistent', ('J', 'E'), 'pending')  # no error


# ── Thread-safety tests (U1) ──────────────────────────────────────────────


class TestEntityProgressThreadSafety:
    """Verify concurrent updates to entity progress are safe (sync_orchestrator)."""

    def test_concurrent_updates_same_key(self, so):
        """Multiple threads updating the same entity key should not corrupt state."""
        job_id = 'sync-10'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        key = ('Session 10', 'Concurrent')
        errors = []

        def updater(thread_num):
            try:
                for status in ('pending', 'processing', 'done'):
                    so.set_entity_status(job_id, key, status)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=updater, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors  # no exceptions raised
        entry = so._jobs[job_id]['progress'][key]
        assert 'name' in entry and 'journal_name' in entry and 'status' in entry
        assert entry['status'] == 'done'  # last writer wins, but state is valid

    def test_concurrent_updates_different_keys(self, so):
        """Multiple threads updating different keys should not interfere."""
        job_id = 'sync-11'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}

        def updater(journal, entity_name, thread_num):
            key = (journal, entity_name)
            for status in ('pending', 'processing', 'done'):
                so.set_entity_status(job_id, key, status)

        threads = [threading.Thread(target=updater, args=(f'J{i}', f'E{i}', i)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        progress = so._jobs[job_id]['progress']
        assert len(progress) == 20
        for key, entry in progress.items():
            assert entry['status'] == 'done'
            assert entry['name'] == key[1]
            assert entry['journal_name'] == key[0]

    def test_concurrent_get_and_set(self, so):
        """get_entity_progress + set_entity_status under concurrent load."""
        job_id = 'sync-12'
        with so._lock:
            so._jobs[job_id] = {'status': 'running'}
        errors = []

        def getter():
            try:
                for _ in range(50):
                    p = so.get_entity_progress(job_id)
                    assert isinstance(p, dict)
            except Exception as e:
                errors.append(e)

        def setter():
            try:
                for i in range(50):
                    key = (f'J{i % 3}', f'E{i}')
                    so.set_entity_status(job_id, key, 'processing')
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=getter) for _ in range(5)]
        threads += [threading.Thread(target=setter) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors


# ── Integration: SSE output includes entity progress (U1 verification) ─────


class TestSSEOutputWithEntityProgress:
    """Verify the SSE generator emits entity progress events."""

    def test_entity_progress_events_appear_in_stream(self, app_with_queue, stream_sse_job):
        """Entity progress entries created during a job appear in SSE output."""
        from kanka_wiki_updater.review.web import EVENT_ENTITY_PROGRESS

        # Progress entries accumulate on the job while it runs; the SSE
        # generator emits them (from job['progress']) before the stream closes.
        resp = stream_sse_job(
            app_with_queue,
            'test-job-99',
            'completed',
            progress={
                ('Test Journal', 'Test Entity'): {
                    'name': 'Test Entity',
                    'journal_name': 'Test Journal',
                    'status': 'processing',
                },
            },
        )
        assert resp.status_code == 200
        body = resp.data.decode()
        assert f'event: {EVENT_ENTITY_PROGRESS}' in body

    def test_entity_key_only_emitted_once_per_connection(self, app_with_queue, stream_sse_job):
        """Each entity progress key should only appear once per SSE connection."""
        from kanka_wiki_updater.review.web import EVENT_ENTITY_PROGRESS

        resp = stream_sse_job(
            app_with_queue,
            'test-job-100',
            'completed',
            progress={('J1', 'E1'): {'name': 'E1', 'journal_name': 'J1', 'status': 'processing'}},
        )
        assert resp.status_code == 200
        body = resp.data.decode()
        # seen_progress_keys dedupes: exactly one frame for the single key
        assert body.count(f'event: {EVENT_ENTITY_PROGRESS}') == 1

    def test_status_event_on_completion(self, app_with_queue, stream_sse_job):
        """When a running job completes, the SSE stream emits a status event and ends."""
        resp = stream_sse_job(app_with_queue, 'test-job-101', 'completed')
        assert resp.status_code == 200
        body = resp.data.decode()
        # Should contain status event and end marker
        assert '"status": "completed"' in body
        assert 'event: end' in body
