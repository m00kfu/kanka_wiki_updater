"""Unit tests for sync_orchestrator — job lifecycle, progress tracking, and execution.

Covers:
- Job ID generation uniqueness (U1)
- start_sync creates jobs and spawns threads (U1)
- cancel_sync marks jobs as cancelled (U1)
- get_job_status returns correct info (U1)
- list_jobs returns all job summaries (U1)
- set_entity_status updates progress under lock (U1)
- Thread safety of concurrent progress updates (U1)
"""

import threading
import time
from unittest import mock as umock

import pytest


def _wait_terminal(so, job_id, timeout=5.0):
    """Poll until the job reaches a terminal status; return its status dict."""
    deadline = time.time() + timeout
    st = None
    while time.time() < deadline:
        st = so.get_job_status(job_id)
        if st is not None and st['status'] in ('completed', 'error', 'cancelled'):
            return st
        time.sleep(0.02)
    return st


# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def so():
    """Import sync_orchestrator fresh for each test.

    Resets both job state and the counter before AND after each test
    to ensure isolation regardless of test execution order.
    """
    from kanka_wiki_updater.sync import sync_orchestrator as so_mod

    # Reset before test
    so_mod._jobs.clear()
    so_mod._job_counter[0] = 0
    yield so_mod
    # Reset after test (cleanup)
    so_mod._jobs.clear()
    so_mod._job_counter[0] = 0


# ── Job ID generation (U1) ─────────────────────────────────────────────────


class TestJobIdGeneration:
    """Verify unique job IDs are generated."""

    def test_first_job_id(self, so):
        assert so._next_job_id() == 'sync-1'

    def test_sequential_ids(self, so):
        ids = [so._next_job_id() for _ in range(5)]
        expected = ['sync-1', 'sync-2', 'sync-3', 'sync-4', 'sync-5']
        assert ids == expected

    def test_ids_are_unique(self, so):
        ids = {so._next_job_id() for _ in range(100)}
        assert len(ids) == 100


# ── start_sync (U1) ────────────────────────────────────────────────────────


class TestStartSync:
    """Verify start_sync creates jobs and spawns threads."""

    def test_returns_job_id(self, so):
        job_id = so.start_sync(callbacks={})
        assert isinstance(job_id, str)
        assert job_id.startswith('sync-')

    def test_creates_job_entry(self, so):
        job_id = so.start_sync(callbacks={})
        with so._lock:
            job = so._jobs[job_id]
        assert job['status'] == 'running'
        assert isinstance(job['started_at'], float)
        assert job['finished_at'] is None

    def test_thread_starts_and_completes(self, so):
        """A sync that calls no callbacks should complete quickly."""
        mock_ingest = umock.patch(
            'kanka_wiki_updater.sync.sync_orchestrator.run_ingest',
            side_effect=lambda **kw: None,
        )
        with mock_ingest:
            job_id = so.start_sync(callbacks={})
            # Keep patch alive while thread runs
            import time

            time.sleep(0.5)

        status = so.get_job_status(job_id)
        assert status is not None
        assert status['status'] == 'completed'
        assert isinstance(status['finished_at'], float)

    def test_cancel_event_is_per_job(self, so):
        """Each job owns its cancel_event; cancel_sync signals only that job."""
        job_a = so.create_job()
        job_b = so.create_job()
        assert job_a != job_b
        assert so._jobs[job_a]['cancel_event'] is not so._jobs[job_b]['cancel_event']
        assert not so._jobs[job_a]['cancel_event'].is_set()
        assert so.cancel_sync(job_a) is True
        assert so._jobs[job_a]['cancel_event'].is_set()
        assert not so._jobs[job_b]['cancel_event'].is_set()

    def test_error_sets_status_to_error(self, so):
        """If run_ingest raises, status should be 'error'."""
        mock_ingest = umock.patch(
            'kanka_wiki_updater.sync.sync_orchestrator.run_ingest',
            side_effect=RuntimeError('test failure'),
        )
        with mock_ingest:
            job_id = so.start_sync(callbacks={})
            # Keep patch alive while thread runs and raises
            import time

            time.sleep(1.0)

        status = so.get_job_status(job_id)
        assert status is not None
        assert status['status'] == 'error'
        assert 'test failure' in status['error']  # error message is stored


# ── cancel_sync (U1) ───────────────────────────────────────────────────────


class TestCancelSync:
    """Verify cancel_sync marks jobs as cancelled."""

    def test_cancels_running_job(self, so):
        job_id = so.start_sync(callbacks={})
        import time

        time.sleep(0.1)  # let thread start
        result = so.cancel_sync(job_id)
        assert result is True

        status = so.get_job_status(job_id)
        assert status['status'] == 'cancelled'
        assert isinstance(status['finished_at'], float)

    def test_returns_false_for_unknown_job(self, so):
        result = so.cancel_sync('nonexistent')
        assert result is False


# ── get_job_status (U1) ───────────────────────────────────────────────────


class TestGetJobStatus:
    """Verify get_job_status returns correct info."""

    def test_returns_none_for_unknown_job(self, so):
        assert so.get_job_status('unknown') is None

    def test_returns_full_info(self, so):
        job_id = so.start_sync(callbacks={})
        status = so.get_job_status(job_id)
        assert status['job_id'] == job_id
        assert status['status'] == 'running'
        assert isinstance(status['started_at'], float)
        assert status['finished_at'] is None

    def test_progress_included(self, so):
        """Progress dict should be included in the status."""
        job_id = so.start_sync(callbacks={})
        key = ('J1', 'E1')
        so.set_entity_status(job_id, key, 'processing')

        import time

        time.sleep(0.2)  # let thread finish

        status = so.get_job_status(job_id)
        assert key in status['progress']
        assert status['progress'][key]['status'] == 'processing'


# ── list_jobs (U1) ─────────────────────────────────────────────────────────


class TestListJobs:
    """Verify list_jobs returns summaries of all jobs."""

    def test_empty_list(self, so):
        jobs = so.list_jobs()
        assert jobs == []

    def test_returns_all_jobs(self, so):
        so.start_sync(callbacks={})
        so.start_sync(callbacks={})
        import time

        time.sleep(0.3)  # let threads finish

        jobs = so.list_jobs()
        assert len(jobs) == 2
        for job in jobs:
            assert 'job_id' in job
            assert 'status' in job
            assert 'started_at' in job
            assert 'finished_at' in job


# ── set_entity_status (U1) ────────────────────────────────────────────────


class TestSetEntityStatus:
    """Verify entity progress entries are created and updated correctly."""

    def test_creates_entry(self, so):
        job_id = so.start_sync(callbacks={})
        key = ('Session 1', 'Kael')
        so.set_entity_status(job_id, key, 'processing')

        import time

        time.sleep(0.2)
        status = so.get_job_status(job_id)
        entry = status['progress'][key]
        assert entry['name'] == 'Kael'
        assert entry['journal_name'] == 'Session 1'
        assert entry['status'] == 'processing'

    def test_updates_entry(self, so):
        job_id = so.start_sync(callbacks={})
        key = ('J1', 'E1')
        so.set_entity_status(job_id, key, 'pending')
        so.set_entity_status(job_id, key, 'processing')

        import time

        time.sleep(0.2)
        status = so.get_job_status(job_id)
        assert status['progress'][key]['status'] == 'processing'

    def test_extra_fields_merged(self, so):
        job_id = so.start_sync(callbacks={})
        key = ('J1', 'E1')
        so.set_entity_status(
            job_id,
            key,
            'error',
            error_message='timeout',
            source_journal_url='https://example.com/123',
        )

        import time

        time.sleep(0.2)
        status = so.get_job_status(job_id)
        entry = status['progress'][key]
        assert entry['error_message'] == 'timeout'
        assert entry['source_journal_url'] == 'https://example.com/123'

    def test_none_extra_fields_ignored(self, so):
        job_id = so.start_sync(callbacks={})
        key = ('J1', 'E1')
        so.set_entity_status(job_id, key, 'done', error_message=None)

        import time

        time.sleep(0.2)
        status = so.get_job_status(job_id)
        assert 'error_message' not in status['progress'][key]

    def test_invalid_status_raises(self, so):
        job_id = so.start_sync(callbacks={})
        with pytest.raises(ValueError, match='Invalid entity status'):
            so.set_entity_status(job_id, ('J', 'E'), 'bogus')

    def test_unknown_job_is_safe_noop(self, so):
        so.set_entity_status('nonexistent', ('J', 'E'), 'pending')  # no error


# ── set_job_phase (sync startup phases) ─────────────────────────────────────


class TestSetJobPhase:
    """set_job_phase records the current phase on the job record.

    The web status-poll fallback reads ``phase`` back from get_job_status /
    list_jobs so reconnects can restore the hint text without SSE frames.
    """

    def test_new_job_has_no_phase(self, so):
        job_id = so.create_job()
        assert so.get_job_status(job_id)['phase'] is None

    def test_set_job_phase_updates_record(self, so):
        job_id = so.create_job()
        so.set_job_phase(job_id, 'indexing', None)
        st = so.get_job_status(job_id)
        assert st['phase'] == {'phase': 'indexing', 'detail': None}

    def test_set_job_phase_overwrites_with_detail(self, so):
        job_id = so.create_job()
        so.set_job_phase(job_id, 'journal', {'index': 2, 'total': 5, 'name': 'Session 2'})
        st = so.get_job_status(job_id)
        assert st['phase'] == {'phase': 'journal', 'detail': {'index': 2, 'total': 5, 'name': 'Session 2'}}

    def test_phase_exposed_in_list_jobs(self, so):
        job_id = so.create_job()
        so.set_job_phase(job_id, 'fetching_journals', {'since': None})
        entry = next(j for j in so.list_jobs() if j['job_id'] == job_id)
        assert entry['phase'] == {'phase': 'fetching_journals', 'detail': {'since': None}}

    def test_unknown_job_is_safe_noop(self, so):
        so.set_job_phase('no-such-job', 'indexing')  # must not raise


# ── Thread safety (U1) ────────────────────────────────────────────────────


class TestThreadSafety:
    """Verify concurrent progress updates are safe."""

    def test_concurrent_updates_same_key(self, so):
        job_id = so.start_sync(callbacks={})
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

        assert not errors
        status = so.get_job_status(job_id)
        entry = status['progress'][key]
        assert 'name' in entry and 'journal_name' in entry and 'status' in entry
        assert entry['status'] == 'done'

    def test_concurrent_updates_different_keys(self, so):
        job_id = so.start_sync(callbacks={})

        def updater(journal, entity_name, thread_num):
            key = (journal, entity_name)
            for status in ('pending', 'processing', 'done'):
                so.set_entity_status(job_id, key, status)

        threads = [threading.Thread(target=updater, args=(f'J{i}', f'E{i}', i)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        status = so.get_job_status(job_id)
        assert len(status['progress']) == 20
        for key, entry in status['progress'].items():
            assert entry['status'] == 'done'
            assert entry['name'] == key[1]
            assert entry['journal_name'] == key[0]

    def test_concurrent_get_and_set(self, so):
        job_id = so.start_sync(callbacks={})
        errors = []

        def getter():
            try:
                for _ in range(50):
                    p = so.get_job_status(job_id)
                    assert isinstance(p, dict) and 'progress' in p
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


# ── Two-phase job API (M9) ─────────────────────────────────────────────────


class TestTwoPhaseApi:
    """create_job registers a pending record; start_job launches it."""

    def test_create_job_registers_pending(self, so):
        job_id = so.create_job()
        assert job_id.startswith('sync-')
        st = so.get_job_status(job_id)
        assert st['status'] == 'pending'
        assert st['started_at'] is None
        assert st['finished_at'] is None
        assert st['error'] is None
        assert isinstance(so._jobs[job_id]['cancel_event'], threading.Event)
        assert not so._jobs[job_id]['cancel_event'].is_set()

    def test_start_job_moves_to_running(self, so):
        job_id = so.create_job()
        release = threading.Event()
        so.start_job(job_id, lambda cancel_event: release.wait(timeout=5))
        st = so.get_job_status(job_id)
        assert st['status'] == 'running'
        assert isinstance(st['started_at'], float)
        release.set()

    def test_start_job_twice_raises(self, so):
        job_id = so.create_job()
        release = threading.Event()
        so.start_job(job_id, lambda cancel_event: release.wait(timeout=5))
        with pytest.raises(ValueError, match='not pending'):
            so.start_job(job_id, lambda cancel_event: None)
        release.set()

    def test_start_unknown_job_raises_keyerror(self, so):
        with pytest.raises(KeyError, match='Unknown job'):
            so.start_job('nope', lambda cancel_event: None)

    def test_cancel_before_start_blocks_start(self, so):
        """A job cancelled while still pending cannot be started afterwards."""
        job_id = so.create_job()
        assert so.cancel_sync(job_id) is True
        with pytest.raises(ValueError, match='not pending'):
            so.start_job(job_id, lambda cancel_event: None)
        assert so.get_job_status(job_id)['status'] == 'cancelled'


# ── Real cancellation (M9) ─────────────────────────────────────────────────


class TestCancelSyncReal:
    """cancel_sync signals the job's own event and the worker observes it."""

    def test_cancel_event_observed_by_worker(self, so):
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
        assert so.cancel_sync(job_id) is True
        assert observed.wait(timeout=2), 'worker thread never observed the cancel event'
        st = so.get_job_status(job_id)
        assert st['status'] == 'cancelled'
        assert isinstance(st['finished_at'], float)

    def test_cancel_of_terminal_job_is_noop_but_found(self, so):
        """Cancelling an already-completed job returns True without flipping status."""
        job_id = so.create_job()
        so.start_job(job_id, lambda cancel_event: None)
        _wait_terminal(so, job_id)
        assert so.cancel_sync(job_id) is True
        # The runner's finally block must not resurrect/overwrite terminal state;
        # cancel_sync itself leaves terminal jobs untouched.
        assert so._jobs[job_id]['status'] in ('completed', 'cancelled')


# ── Bounded job store / eviction (M9) ──────────────────────────────────────


class TestEviction:
    """Terminal/pending jobs are evicted; running jobs never are."""

    def test_cap_evicts_oldest_terminal(self, so, monkeypatch):
        monkeypatch.setattr(so, '_MAX_JOBS', 2)
        ids = []
        for _ in range(5):
            jid = so.create_job()
            so.start_job(jid, lambda cancel_event: None)
            _wait_terminal(so, jid)
            ids.append(jid)
        assert len(so._jobs) <= 2
        assert ids[-1] in so._jobs, 'newest terminal job must survive'
        assert ids[0] not in so._jobs, 'oldest terminal job must be evicted'

    def test_ttl_evicts_expired_terminal(self, so, monkeypatch):
        monkeypatch.setattr(so, '_TERMINAL_TTL', 0.05)
        old = so.create_job()
        so.start_job(old, lambda cancel_event: None)
        _wait_terminal(so, old)
        time.sleep(0.1)  # let the terminal record expire
        fresh = so.create_job()  # eviction pass runs inside create_job
        assert old not in so._jobs
        assert fresh in so._jobs

    def test_running_never_evicted(self, so, monkeypatch):
        monkeypatch.setattr(so, '_MAX_JOBS', 0)
        release = threading.Event()
        running = so.create_job()
        so.start_job(running, lambda cancel_event: release.wait(timeout=10))

        # Seed completed jobs directly (with cap=0 a real worker's terminal
        # state is evicted within the same lock hold, so polling for it would
        # race). The eviction pass must skip the running job regardless.
        now = time.time()
        for i in range(3):
            so._jobs[f'sync-done-{i}'] = {
                'status': 'completed',
                'started_at': now,
                'finished_at': now,
                'progress': {},
                'error': None,
                'cancel_event': threading.Event(),
                '_registered_at': now,
            }

        fresh = so.create_job()  # eviction pass runs inside create_job
        assert running in so._jobs
        assert so._jobs[running]['status'] == 'running'
        assert all(f'sync-done-{i}' not in so._jobs for i in range(3))
        assert fresh in so._jobs

        release.set()
        # Once the running job turns terminal it becomes evictable too.
        deadline = time.time() + 5
        while time.time() < deadline and running in so._jobs:
            time.sleep(0.02)
        assert running not in so._jobs

    def test_stale_pending_reaped(self, so, monkeypatch):
        monkeypatch.setattr(so, '_TERMINAL_TTL', 0.05)
        stale = so.create_job()  # pending, never started
        with so._lock:
            so._jobs[stale]['_registered_at'] -= 10
        fresh = so.create_job()
        assert stale not in so._jobs, 'stale pending record must be reaped'
        assert fresh in so._jobs
        assert so._jobs[fresh]['status'] == 'pending'


# ── Error surfacing (M9) ───────────────────────────────────────────────────


class TestErrorSurfacing:
    """get_job_status and list_jobs both carry the stored error message."""

    def test_list_jobs_includes_error(self, so):
        with umock.patch.object(so, 'run_ingest', side_effect=RuntimeError('boom')):
            job_id = so.start_sync(callbacks={})
            _wait_terminal(so, job_id)
        jobs = {j['job_id']: j for j in so.list_jobs()}
        assert job_id in jobs
        assert jobs[job_id]['status'] == 'error'
        assert 'boom' in jobs[job_id]['error']


class TestResultCapture:
    """The worker body's return value lands on the job record (dual delivery
    for long-running jobs whose SSE stream may drop near completion)."""

    def test_completed_job_carries_result(self, so):
        job_id = so.create_job()
        so.start_job(job_id, lambda cancel_event: {'answer': 42})
        st = _wait_terminal(so, job_id)
        assert st['status'] == 'completed'
        assert st['result'] == {'answer': 42}

    def test_pending_job_result_is_none(self, so):
        job_id = so.create_job()
        st = so.get_job_status(job_id)
        assert st['result'] is None

    def test_result_visible_in_list_jobs(self, so):
        job_id = so.create_job()
        so.start_job(job_id, lambda cancel_event: 'payload')
        _wait_terminal(so, job_id)
        jobs = {j['job_id']: j for j in so.list_jobs()}
        assert jobs[job_id]['result'] == 'payload'

    def test_error_job_has_no_result(self, so):
        def boom(cancel_event):
            raise RuntimeError('boom')

        job_id = so.create_job()
        so.start_job(job_id, boom)
        st = _wait_terminal(so, job_id)
        assert st['status'] == 'error'
        assert st['result'] is None


# ── Concurrent job ID generation (M9) ──────────────────────────────────────


class TestConcurrentJobIds:
    """_next_job_id runs under _lock; concurrent create_job stays unique."""

    def test_concurrent_create_job_ids_unique(self, so):
        ids = []
        ids_lock = threading.Lock()

        def worker():
            local = [so.create_job() for _ in range(25)]
            with ids_lock:
                ids.extend(local)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(ids) == 200
        assert len(set(ids)) == 200
