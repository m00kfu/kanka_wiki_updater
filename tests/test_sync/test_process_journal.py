"""H5 regression: the retry-journal path must pass entity *names* (not IDs)
as ``known_names`` to ``propose_new_entities``.

``build_entity_index`` is keyed by entity ID (int). The retry thread used to
compute ``known_names = set(index.keys())``, so new-entity dedup
(``_is_known_entity`` plus the prompt's known-names list) was silently
disabled on that path. The retry path now delegates to
``ingest_journal._process_journal`` with ``set(name_to_id.keys())`` — the
same set ``run_ingest`` uses.
"""

import threading
from unittest import mock as umock

JOURNAL = {
    'id': '7',
    'name': 'Session 7',
    'entry': '<p>Test journal.</p>',
    'date': '2024-03-01',
    'updated_at': '2024-03-01T00:00:00Z',
}

INDEX = {
    42: {'name': 'Kael Ironfist', 'kind': 'character', 'local_id': 101, 'entry': '<p>Old.</p>'},
    99: {'name': 'Vexara the Veiled', 'kind': 'location', 'local_id': 102, 'entry': '<p>Old.</p>'},
}


def _proposal(entity_id):
    name = INDEX[entity_id]['name']
    return {
        'proposal_type': 'update',
        'entity_id': entity_id,
        'entity_kind': INDEX[entity_id]['kind'],
        'entity_local_id': INDEX[entity_id]['local_id'],
        'entity_name': name,
        'source_journal': 'Session 7',
        '_journal_id': '7',
        'previous_entry': '<p>Old.</p>',
        'proposed_entry': '<p>New.</p>',
        'relation_changes': [],
        'status': 'pending',
    }


def test_retry_thread_passes_entity_names_as_known_names(state_db, app_with_queue):
    """Drive the real /api/sync/retry-journal endpoint and capture the
    known_names set handed to propose_new_entities."""
    from kanka_wiki_updater.core import state
    from kanka_wiki_updater.review import web as rw
    from kanka_wiki_updater.sync import ingest_journal as ij

    mock_client = umock.MagicMock()
    mock_client.get_journals.return_value = [JOURNAL]

    captured = {}
    queued = threading.Event()
    real_append = state.append_to_queue

    def capture_known_names(journal, known_names):
        captured['known_names'] = set(known_names)
        return []

    def append_wrapper(proposals):
        result = real_append(proposals)
        queued.set()
        return result

    with (
        umock.patch.object(rw, 'KankaClient', return_value=mock_client),
        umock.patch('kanka_wiki_updater.core.entity_match.build_entity_index', return_value=dict(INDEX)),
        umock.patch.object(ij, 'find_mentioned_entities', return_value=[42]),
        umock.patch.object(ij, 'propose_new_entities', side_effect=capture_known_names),
        umock.patch.object(ij, 'propose_update', side_effect=lambda eid, *a, **k: _proposal(eid)),
        umock.patch.object(state, 'append_to_queue', side_effect=append_wrapper),
    ):
        resp = app_with_queue.post('/api/sync/retry-journal', json={'journal': 'Session 7'})
        assert resp.status_code == 200

        # The retry thread runs in the background; wait for its queue write.
        assert queued.wait(timeout=10), 'retry thread never queued a proposal'

    rw._sync_cancelled.clear()

    known = captured['known_names']
    # Entity NAMES, not entity IDs — IDs would silently disable dedup.
    assert known == {'Kael Ironfist', 'Vexara the Veiled'}
    assert all(isinstance(n, str) for n in known)
