import unittest.mock as mock

import pytest

# ── SQLite state fixture (Phase 1) ────────────────────────────────────────


@pytest.fixture
def state_db(tmp_path, monkeypatch):
    """Point state at a fresh SQLite DB in tmp_path."""
    import kanka_wiki_updater.core.config as config
    from kanka_wiki_updater.core import db

    monkeypatch.setattr(config, 'DATA_DIR', str(tmp_path))
    db.close_all()
    db.init_db()
    yield
    db.close_all()


# ── Environment fixture ────────────────────────────────────────────────────


@pytest.fixture(autouse=True, scope='session')
def mock_env():
    """Set minimal env vars for modules that require them.

    Uses an explicit session-scoped MonkeyPatch (unconditional override +
    restore at teardown) so a real KANKA_TOKEN exported in the developer's
    shell can never leak into test runs. (A function-scoped ``monkeypatch``
    fixture cannot be requested from a session-scoped one.)
    """
    mp = pytest.MonkeyPatch()
    mp.setenv('KANKA_TOKEN', 'test-token')
    mp.setenv('KANKA_CAMPAIGN_ID', '1')
    # Force relation generation on in tests so existing behaviour is preserved.
    # (the local .env file may have GENERATE_RELATIONS=0 for dev convenience).
    import kanka_wiki_updater.core.config as config

    config.GENERATE_RELATIONS = True
    yield
    mp.undo()


@pytest.fixture
def mock_requests(monkeypatch):
    """Provide a mocked requests module."""
    monkeypatch.setattr('kanka_wiki_updater.llm.providers.requests', mock)


# ── Shared queue fixtures (moved from test_review_web.py) ───────────────────


@pytest.fixture
def seed_queue(state_db):
    """Seed the SQLite queue with a list of proposals."""

    def _seed(proposals):
        from kanka_wiki_updater.core import state

        state.save_queue({'proposals': proposals, '_tree_state': {'per_tab': {}}})

    return _seed


@pytest.fixture
def mock_queue(seed_queue):
    """Seed a temporary queue with mixed proposal types."""
    proposals = [
        {
            'proposal_id': 'pid-0',
            'proposal_type': 'new_entity',
            'entity_name': 'Vexara the Veiled',
            'suggested_type': 'character',
            'draft_entry': 'A mysterious sorceress.',
            'source_journal': 'Session 12',
            'status': 'pending',
        },
        {
            'proposal_id': 'pid-1',
            'proposal_type': 'update',
            'entity_name': 'Kael Ironfist',
            'entity_kind': 'character',
            'entity_id': '42',
            'entity_local_id': 101,
            'source_journal': 'Session 13',
            'change_summary': 'Updated synopsis.',
            'previous_entry': '<p>Old text.</p>',
            'proposed_entry': '<p>New text with allies.</p>',
            'relation_changes': [
                {
                    'action': 'create',
                    'relation': 'ally',
                    'target_name': 'Vexara the Veiled',
                    'attitude': 'cautious trust',
                    'reason': 'Met at Ironhold.',
                }
            ],
            'status': 'pending',
        },
    ]
    seed_queue(proposals)


@pytest.fixture
def app_with_queue(mock_queue):
    """Create a Flask test client with the review_web app and a seeded queue."""
    from kanka_wiki_updater.review.web import create_app, sse

    # Reset module-level sync job state between tests
    sse._sync_buffers.clear()
    from kanka_wiki_updater.sync import sync_orchestrator as so

    so._jobs.clear()

    app = create_app()
    app.config['TESTING'] = True

    client = app.test_client()

    yield client


@pytest.fixture
def stream_sse_job():
    """Drive /api/sync/output through a terminal-status transition.

    The endpoint returns 404 for jobs that are ALREADY terminal when the
    connection is established (this prevents EventSource infinite-reconnect
    loops). Tests that want to observe terminal-status events must therefore
    connect while the job is still 'running' and flip its status from a
    background thread mid-stream — which is what this helper does.

    Returns a callable::

        resp = stream_sse_job(client, job_id, 'completed',
                              buffer=None, progress=None)

    The response body contains the drained buffer frames, any entity-progress
    events, the final ``status_change`` event, and the ``end`` marker.
    """
    import threading
    import time
    from collections import deque

    from kanka_wiki_updater.review.web import sse
    from kanka_wiki_updater.sync import sync_orchestrator as so

    def _stream(client, job_id, final_status, buffer=None, progress=None, delay=0.1):
        # Seed the orchestrator job record (the single source of lifecycle
        # truth) plus the web-side SSE buffer.
        so._jobs[job_id] = {
            'status': 'running',
            'started_at': time.time(),
            'finished_at': None,
            'progress': progress if progress is not None else {},
            'error': None,
            'cancel_event': threading.Event(),
            '_registered_at': time.time(),
        }
        sse._sync_buffers[job_id] = buffer if buffer is not None else deque(maxlen=500)

        def _flip():
            time.sleep(delay)
            so._jobs[job_id]['status'] = final_status

        t = threading.Thread(target=_flip, daemon=True)
        t.start()
        try:
            return client.get(f'/api/sync/output?job_id={job_id}')
        finally:
            t.join(timeout=2)

    return _stream
