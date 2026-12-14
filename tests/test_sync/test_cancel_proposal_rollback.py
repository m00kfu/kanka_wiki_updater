"""H4 regression: mid-journal cancellation must not orphan proposals.

When a sync run is cancelled while a journal is in flight, the partial
proposals already queued for that journal are deleted and the journal stays
unprocessed — so the next run regenerates exactly one clean set.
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
}


def _proposal():
    return {
        'proposal_type': 'update',
        'entity_id': 42,
        'entity_kind': 'character',
        'entity_local_id': 101,
        'entity_name': 'Kael Ironfist',
        'source_journal': 'Session 7',
        '_journal_id': '7',
        'previous_entry': '<p>Old.</p>',
        'proposed_entry': '<p>New.</p>',
        'relation_changes': [],
        'status': 'pending',
    }


def _run_ingest(cancelled, propose_side_effect):
    from kanka_wiki_updater.sync import ingest_journal as ij

    mock_client = umock.MagicMock()
    mock_client.get_journals.return_value = [JOURNAL]

    with (
        umock.patch.object(ij, 'build_entity_index', return_value=dict(INDEX)),
        umock.patch.object(ij, 'find_mentioned_entities', return_value=[42]),
        umock.patch.object(ij, 'propose_new_entities', return_value=[]),
        umock.patch.object(ij, 'build_synopsis_proposal', side_effect=propose_side_effect),
    ):
        return ij.run_ingest(client=mock_client, callbacks=None, cancelled_event=cancelled)


def _queue_journal_proposals():
    from kanka_wiki_updater.core import state

    return [p for p in state.load_queue()['proposals'] if p.get('source_journal') == 'Session 7']


class TestMidJournalCancelRollback:
    def test_cancel_mid_journal_removes_partial_proposals(self, state_db):
        """Cancel landing during an entity's LLM call rolls back the journal's queue entries."""
        from kanka_wiki_updater.core import state

        cancelled = threading.Event()

        def propose_then_cancel(*args, **kwargs):
            # Simulate the cancel arriving while this entity is in flight:
            # the proposal gets queued, then the cancellation check fires.
            cancelled.set()
            return _proposal()

        _run_ingest(cancelled, propose_then_cancel)

        # No orphaned proposals for the cancelled journal...
        assert _queue_journal_proposals() == []
        # ...and the journal is NOT marked processed, so the next run regenerates it.
        assert '7' not in {str(j) for j in state.get_processed_journal_ids()}

    def test_rerun_after_cancel_queues_exactly_one_set(self, state_db):
        """A fresh run after a cancelled one produces a single clean proposal set."""
        from kanka_wiki_updater.core import state

        cancelled = threading.Event()

        def propose_then_cancel(*args, **kwargs):
            cancelled.set()
            return _proposal()

        _run_ingest(cancelled, propose_then_cancel)
        assert _queue_journal_proposals() == []

        # Second run: cancel already clear — the journal is reprocessed normally.
        fresh_cancel = threading.Event()
        summary = _run_ingest(fresh_cancel, lambda *a, **k: _proposal())

        assert summary['journals_processed'] == 1
        queue = _queue_journal_proposals()
        assert len(queue) == 1
        assert queue[0]['status'] == 'pending'
        assert '7' in {str(j) for j in state.get_processed_journal_ids()}

    def test_delete_helper_preserves_non_pending_entries(self, state_db):
        """The rollback helper never touches applied/rejected entries (revert linkage)."""
        from kanka_wiki_updater.core import state

        state.save_queue(
            {
                'proposals': [
                    {**_proposal(), 'status': 'pending'},
                    {**_proposal(), 'status': 'applied'},
                    {**_proposal(), 'status': 'rejected'},
                    {
                        **_proposal(),
                        'entity_name': 'Other',
                        'source_journal': 'Session 8',
                        '_journal_id': '8',
                        'status': 'pending',
                    },
                ],
                '_tree_state': {'per_tab': {}},
            }
        )

        removed = state.delete_pending_journal_proposals('7', journal_title='Session 7')

        assert removed == 1
        remaining = state.load_queue()['proposals']
        assert len(remaining) == 3
        assert all(p['status'] != 'pending' or p['source_journal'] != 'Session 7' for p in remaining)

    def test_delete_helper_falls_back_to_title_match(self, state_db):
        """Entries lacking ``_journal_id`` match on ``source_journal`` title."""
        from kanka_wiki_updater.core import state

        legacy = {k: v for k, v in _proposal().items() if k != '_journal_id'}
        state.save_queue({'proposals': [legacy], '_tree_state': {'per_tab': {}}})

        removed = state.delete_pending_journal_proposals('999', journal_title='Session 7')

        assert removed == 1
        assert state.load_queue()['proposals'] == []


def test_retry_thread_cancel_rolls_back_partial_proposals(state_db, app_with_queue):
    """A retry-journal run cancelled mid-loop rolls back the journal's partial proposals.

    Drives the real /api/sync/retry-journal endpoint. The first entity's LLM
    call sets the job's own cancel event; the entity loop then breaks and the
    thread must delete the journal's pending proposals.
    """
    from kanka_wiki_updater.core import state
    from kanka_wiki_updater.review import web as rw
    from kanka_wiki_updater.sync import ingest_journal as ij
    from kanka_wiki_updater.sync import sync_orchestrator as so

    mock_client = umock.MagicMock()
    mock_client.get_journals.return_value = [JOURNAL]

    two_entity_index = {
        42: {'name': 'Kael Ironfist', 'kind': 'character', 'local_id': 101, 'entry': ''},
        99: {'name': 'Vexara the Veiled', 'kind': 'character', 'local_id': 102, 'entry': ''},
    }

    cancel_seen = []

    def propose_then_cancel(entity_id, *args, **kwargs):
        proposal = _proposal()
        proposal['entity_id'] = entity_id
        proposal['entity_name'] = INDEX[entity_id]['name']
        proposal['entity_local_id'] = INDEX[entity_id]['local_id']
        if entity_id == 42:
            # Cancel lands during the first entity's LLM call — signal the
            # orchestrator job's own cancel_event (the registry holds exactly
            # this one job; the app_with_queue fixture clears it per test).
            for job in so._jobs.values():
                job['cancel_event'].set()
            cancel_seen.append(entity_id)
        return proposal

    # Deterministic completion signal: wrap the rollback helper (delegating to
    # the real implementation) so the test knows when cleanup has run.
    cleanup_done = threading.Event()
    cleanup_calls = []
    real_delete = state.delete_pending_journal_proposals

    def delete_wrapper(journal_id, journal_title=None):
        result = real_delete(journal_id, journal_title=journal_title)
        cleanup_calls.append((journal_id, journal_title, result))
        cleanup_done.set()
        return result

    with (
        umock.patch.object(rw, 'KankaClient', return_value=mock_client),
        umock.patch('kanka_wiki_updater.core.entity_match.build_entity_index', return_value=dict(two_entity_index)),
        umock.patch.object(ij, 'find_mentioned_entities', return_value=[42, 99]),
        umock.patch.object(ij, 'propose_new_entities', return_value=[]),
        umock.patch.object(ij, 'build_synopsis_proposal', side_effect=propose_then_cancel),
        umock.patch.object(state, 'delete_pending_journal_proposals', side_effect=delete_wrapper),
    ):
        resp = app_with_queue.post('/api/sync/retry-journal', json={'journal': 'Session 7'})
        assert resp.status_code == 200

        # The retry thread runs in the background; wait for its rollback to run.
        assert cleanup_done.wait(timeout=10), 'retry thread never reached the cancel rollback'

    assert cancel_seen == [42]
    # Cleanup ran for this journal and removed the partial proposal.
    assert cleanup_calls and cleanup_calls[0][0] == '7'
    assert cleanup_calls[0][2] >= 1
    assert _queue_journal_proposals() == []
