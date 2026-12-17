"""Tests for SQLite-backed local state persistence."""

import sqlite3
import threading

import pytest

from kanka_wiki_updater.core import db, state


@pytest.fixture
def state_db(tmp_path, monkeypatch):
    """Point state at a fresh SQLite DB in tmp_path."""
    import kanka_wiki_updater.core.config as config

    monkeypatch.setattr(config, 'DATA_DIR', str(tmp_path))
    db.close_all()
    db.init_db()
    yield
    db.close_all()


# ── Missing DB → defaults ──────────────────────────────────────────────────


def test_load_queue_empty(state_db):
    result = state.load_queue()
    assert isinstance(result, dict)
    assert result['proposals'] == []
    assert 'per_tab' in result['_tree_state']


def test_get_last_sync_none(state_db):
    assert state.get_last_sync() is None


def test_get_processed_journal_ids_empty(state_db):
    result = state.get_processed_journal_ids()
    assert isinstance(result, set)
    assert len(result) == 0


def test_get_last_applied_batch_none(state_db):
    assert state.get_last_applied_batch() is None


# ── save_queue / load_queue round-trip ─────────────────────────────────────


def test_save_and_load_queue_roundtrip(state_db):
    items = [
        {'proposal_id': 'a1', 'proposal_type': 'update', 'entity_name': 'Alice'},
        {'proposal_id': 'b2', 'proposal_type': 'new_entity', 'entity_name': 'Bob'},
    ]
    state.save_queue({'proposals': items})
    result = state.load_queue()
    assert isinstance(result, dict)
    assert result['proposals'] == items


def test_load_queue_backfills_missing_proposal_ids(state_db):
    """Legacy rows without proposal_id get one generated, persisted, and
    stable across subsequent loads (migrate-on-first-read)."""
    state.save_queue({'proposals': [{'proposal_type': 'update', 'entity_name': 'Alice'}]})
    result = state.load_queue()
    pid = result['proposals'][0]['proposal_id']
    assert isinstance(pid, str) and len(pid) == 32
    # Persisted: a second load returns the same ID (no regeneration).
    result2 = state.load_queue()
    assert result2['proposals'][0]['proposal_id'] == pid
    # Existing IDs are never overwritten.
    state.save_queue({'proposals': [{'proposal_id': 'keep-me', 'entity_name': 'Bob'}]})
    assert state.load_queue()['proposals'][0]['proposal_id'] == 'keep-me'


def test_queue_manager_save_queue_wraps_plain_list_preserving_tree_state(state_db):
    """The review-layer shim wraps plain lists and preserves tree_state.

    state.save_queue is wrapped-dict only; the list-wrapping behaviour
    lives in queue_manager.save_queue (the documented review-layer API).
    """
    from kanka_wiki_updater.review import queue_manager

    # First write a tree_state
    wrapped = {
        'proposals': [{'id': 1}],
        '_tree_state': {'per_tab': {'new': {'expanded': ['x'], 'selected_id': None}, 'reviewed': {}, 'sync': {}}},
    }
    queue_manager.save_queue(wrapped)

    # Now write a plain list — tree_state should be preserved
    queue_manager.save_queue([{'id': 2, 'proposal_id': 'p2'}])
    result = queue_manager.load_queue()
    assert result['proposals'] == [{'id': 2, 'proposal_id': 'p2'}]
    assert 'per_tab' in result['_tree_state']


def test_save_queue_rejects_plain_list(state_db):
    """Plain lists fail loudly — the wrap lives in queue_manager.save_queue."""
    with pytest.raises(TypeError):
        state.save_queue([{'id': 1}])


def test_save_queue_accepts_wrapped_format(state_db):
    wrapped = {
        'proposals': [{'a': 1, 'proposal_id': 'p1'}],
        '_tree_state': {'per_tab': {'new': {'expanded': [], 'selected_id': None}, 'reviewed': {}, 'sync': {}}},
    }
    state.save_queue(wrapped)
    result = state.load_queue()
    assert result['proposals'] == [{'a': 1, 'proposal_id': 'p1'}]


# ── append_to_queue ────────────────────────────────────────────────────────


def test_append_to_queue_adds_items(state_db):
    state.save_queue({'proposals': [{'id': 1}]})
    state.append_to_queue([{'id': 2}, {'id': 3}])
    result = state.load_queue()
    assert len(result['proposals']) == 3
    assert result['proposals'][0]['id'] == 1
    assert result['proposals'][2]['id'] == 3


def test_append_to_queue_empty_list(state_db):
    state.save_queue({'proposals': [{'id': 1}]})
    state.append_to_queue([])
    result = state.load_queue()
    assert len(result['proposals']) == 1


def test_order_preserved_after_appends(state_db):
    for i in range(5):
        state.append_to_queue([{'seq': i}])
    result = state.load_queue()
    ids = [p['seq'] for p in result['proposals']]
    assert ids == [0, 1, 2, 3, 4]


# ── update_queue modifier ──────────────────────────────────────────────────


def test_update_queue_modifier_mutates_and_persists(state_db):
    state.save_queue({'proposals': [{'id': 1}]})

    def _remove_first(data):
        data['proposals'].pop(0)

    state.update_queue(_remove_first)
    result = state.load_queue()
    assert len(result['proposals']) == 0


def test_update_queue_empty_initial(state_db):
    def _add_one(data):
        data['proposals'].append({'new': True})

    state.update_queue(_add_one)
    result = state.load_queue()
    # load_queue backfills proposal_id, so compare the seeded keys only.
    assert len(result['proposals']) == 1
    assert result['proposals'][0]['new'] is True


# ── Default tree-state isolation ───────────────────────────────────────


def test_default_tree_state_factory_returns_fresh_nested_dicts():
    a = state._default_tree_state()
    b = state._default_tree_state()
    assert a == b
    a['per_tab']['new']['expanded'].append('x')
    a['per_tab']['sync']['selected_id'] = 1
    assert b['per_tab']['new']['expanded'] == []
    assert b['per_tab']['sync']['selected_id'] is None


def test_update_queue_modifier_does_not_corrupt_module_default(state_db):
    # DB has no tree_state row, so update_queue starts from the default.
    def _corrupt(data):
        data['_tree_state']['per_tab']['new']['expanded'].append('polluted')

    state.update_queue(_corrupt)

    # The persisted value may contain the mutation, but a fresh default
    # must be pristine (regression: default was assigned by reference).
    fresh = state._default_tree_state()
    assert fresh['per_tab']['new']['expanded'] == []
    # And loading from the *same* DB must still work with a clean default
    # for tabs that were never written... (tree_state row now exists, so
    # the key check is that the factory itself is untouched).
    fresh['per_tab']['sync']['selected_id'] = 42
    assert state._default_tree_state()['per_tab']['sync']['selected_id'] is None


# ── update_queue retry scoping ─────────────────────────────────────────


def test_update_queue_does_not_retry_on_sql_error(state_db, monkeypatch):
    calls = []

    def _fake_transaction():
        calls.append(1)

        class _Boom:
            def __enter__(self):
                raise sqlite3.OperationalError('no such table: proposals')

            def __exit__(self, *exc):
                return False

        return _Boom()

    monkeypatch.setattr(db, 'transaction', _fake_transaction)

    with pytest.raises(sqlite3.OperationalError, match='no such table'):
        state.update_queue(lambda data: None)

    # Non-lock errors must surface immediately — exactly one attempt.
    assert len(calls) == 1


def test_update_queue_retries_on_locked_error(state_db, monkeypatch):
    calls = []

    def _fake_transaction():
        calls.append(1)

        class _Locked:
            def __enter__(self):
                raise sqlite3.OperationalError('database is locked')

            def __exit__(self, *exc):
                return False

        return _Locked()

    monkeypatch.setattr(db, 'transaction', _fake_transaction)
    monkeypatch.setattr(state, '_MAX_RETRIES', 3)
    monkeypatch.setattr(state.time, 'sleep', lambda *_: None)

    with pytest.raises(sqlite3.OperationalError, match='locked'):
        state.update_queue(lambda data: None)

    # Lock errors exhaust the retry budget before propagating.
    assert len(calls) == 3


# ── set_last_sync / get_last_sync ──────────────────────────────────────────


def test_set_and_get_last_sync(state_db):
    state.set_last_sync('2024-01-15T10:30:00')
    assert state.get_last_sync() == '2024-01-15T10:30:00'


def test_set_last_sync_overwrites(state_db):
    state.set_last_sync('first-value')
    state.set_last_sync('second-value')
    assert state.get_last_sync() == 'second-value'


# ── mark_journal_processed idempotency ─────────────────────────────────────


def test_mark_journal_processed_twice_one_row(state_db):
    state.mark_journal_processed(12345)
    state.mark_journal_processed(12345)
    result = state.get_processed_journal_ids()
    assert len(result) == 1
    assert 12345 in result


def test_mark_journal_processed_with_title(state_db):
    state.mark_journal_processed(12345, title='Session 1')
    result = state.get_processed_journal_ids()
    assert 12345 in result


# ── unmark_journal_processed ───────────────────────────────────────────────


def test_unmark_journal_processed_removes_id(state_db):
    state.mark_journal_processed(12345, title='Session 1')
    state.mark_journal_processed(99999)

    assert state.unmark_journal_processed(journal_id=12345) == 1
    remaining = state.get_processed_journal_ids()
    assert remaining == {99999}


def test_unmark_journal_processed_unknown_id_returns_zero(state_db):
    state.mark_journal_processed(12345)
    assert state.unmark_journal_processed(journal_id=77777) == 0
    assert state.get_processed_journal_ids() == {12345}


def test_unmark_journal_processed_by_title_fallback(state_db):
    state.mark_journal_processed(12345, title='Session 1')

    assert state.unmark_journal_processed(title='Session 1') == 1
    assert state.get_processed_journal_ids() == set()


def test_unmark_journal_processed_no_args_is_noop(state_db):
    state.mark_journal_processed(12345)
    assert state.unmark_journal_processed() == 0
    assert state.get_processed_journal_ids() == {12345}


# ── log_applied_batch / get_last_applied_batch / mark_batch_reverted ───────


def test_log_applied_batch_empty(state_db):
    state.log_applied_batch([])
    assert state.get_last_applied_batch() is None


def test_log_and_get_applied_batch(state_db):
    entries = [{'proposal_type': 'update', 'entity_name': 'Alice'}]
    state.log_applied_batch(entries)
    result = state.get_last_applied_batch()
    assert result is not None
    assert result['entries'] == entries
    assert 'run_id' in result
    assert result['reverted'] is False


def test_get_last_applied_batch_skips_reverted(state_db):
    state.log_applied_batch([{'id': 1}])
    first_run_id = state.get_last_applied_batch()['run_id']
    state.log_applied_batch([{'id': 2}])
    second_run_id = state.get_last_applied_batch()['run_id']
    assert second_run_id != first_run_id

    # Mark the newer one reverted — should see the older batch
    state.mark_batch_reverted(second_run_id)
    result = state.get_last_applied_batch()
    assert result is not None
    assert result['run_id'] == first_run_id


def test_no_unreverted_batch_returns_none(state_db):
    state.log_applied_batch([{'id': 1}])
    run_id = state.get_last_applied_batch()['run_id']
    state.mark_batch_reverted(run_id)
    assert state.get_last_applied_batch() is None


def test_mark_batch_reverted_multiple_batches_keeps_older(state_db):
    state.log_applied_batch([{'id': 1}])
    first_run_id = state.get_last_applied_batch()['run_id']
    state.log_applied_batch([{'id': 2}])
    second_run_id = state.get_last_applied_batch()['run_id']

    # Revert only the older batch — should still see the newer one
    state.mark_batch_reverted(first_run_id)
    result = state.get_last_applied_batch()
    assert result is not None
    assert result['run_id'] == second_run_id


# ── Concurrent writers: no lost proposals ──────────────────────────────────


def test_concurrent_writers_no_lost_proposals(state_db):
    """Two threads calling append_to_queue repeatedly — no lost items."""
    num_threads = 4
    per_thread = 50

    def _writer(thread_id):
        for i in range(per_thread):
            state.append_to_queue([{'thread': thread_id, 'seq': i}])

    threads = [threading.Thread(target=_writer, args=(t,)) for t in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    result = state.load_queue()
    assert len(result['proposals']) == num_threads * per_thread


# ── Corrupt DB → raises sqlite3.DatabaseError ──────────────────────────────


def test_corrupt_db_raises_database_error(tmp_path, monkeypatch):
    """Write garbage bytes to the db file; reopening should raise."""
    import kanka_wiki_updater.core.config as config

    db_file = str(tmp_path / 'kanka_wiki_updater.db')
    # Write garbage — not valid SQLite
    with open(db_file, 'wb') as f:
        f.write(b'garbage data that is not sqlite\x00\x01\x02')

    monkeypatch.setattr(config, 'DATA_DIR', str(tmp_path))
    db.close_all()

    # Any read should raise sqlite3.DatabaseError (not silently return defaults)
    with pytest.raises((sqlite3.DatabaseError, sqlite3.OperationalError)):
        state.load_queue()


def test_corrupt_db_raises_on_get_last_sync(tmp_path, monkeypatch):
    import kanka_wiki_updater.core.config as config

    db_file = str(tmp_path / 'kanka_wiki_updater.db')
    with open(db_file, 'wb') as f:
        f.write(b'not a database\x00')

    monkeypatch.setattr(config, 'DATA_DIR', str(tmp_path))
    db.close_all()

    with pytest.raises((sqlite3.DatabaseError, sqlite3.OperationalError)):
        state.get_last_sync()


# ── Per-entity sync outcomes (sync_entity_results) ─────────────────────────


def test_get_entity_results_empty(state_db):
    assert state.get_entity_results() == []


def test_record_and_get_entity_result(state_db):
    state.record_entity_result('Session 12', 'Hulda', 'skipped')
    results = state.get_entity_results()
    assert len(results) == 1
    r = results[0]
    assert r['journal_name'] == 'Session 12'
    assert r['entity_name'] == 'Hulda'
    assert r['status'] == 'skipped'
    assert r['error_message'] is None
    assert r['run_id'] is None
    assert r['updated_at']


def test_record_entity_result_upsert_same_key(state_db):
    """Same (journal, entity) pair upserts instead of duplicating."""
    state.record_entity_result('Session 12', 'Hulda', 'skipped')
    state.record_entity_result('Session 12', 'Hulda', 'done', run_id='run-1')
    results = state.get_entity_results(journal_name='Session 12')
    assert len(results) == 1
    assert results[0]['status'] == 'done'
    assert results[0]['run_id'] == 'run-1'


def test_record_entity_result_error_message(state_db):
    state.record_entity_result('J', 'A', 'error', error_message='boom')
    r = state.get_entity_results()[0]
    assert r['status'] == 'error'
    assert r['error_message'] == 'boom'


def test_get_entity_results_filter_status_and_journal(state_db):
    state.record_entity_result('J1', 'A', 'skipped')
    state.record_entity_result('J1', 'B', 'done')
    state.record_entity_result('J2', 'C', 'skipped')
    skipped = state.get_entity_results(status='skipped')
    assert sorted(r['entity_name'] for r in skipped) == ['A', 'C']
    j1_skipped = state.get_entity_results(status='skipped', journal_name='J1')
    assert [r['entity_name'] for r in j1_skipped] == ['A']


def test_get_entity_results_limit(state_db):
    for i in range(5):
        state.record_entity_result('J', f'E{i}', 'skipped')
    assert len(state.get_entity_results(limit=3)) == 3
