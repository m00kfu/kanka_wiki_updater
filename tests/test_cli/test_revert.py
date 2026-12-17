"""Tests for revert module — relation undo, entry restoration, entity deletion."""

from unittest.mock import MagicMock, patch


class TestRevertRelationResult:
    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_create_deletes_relation(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'id': 'rel-1', 'target_id': 456}]

        rr = {
            'action_taken': 'created',
            'target_name': 'Bob',
            'target_id': 456,
        }
        revert_relation_result(123, rr, client)

        client.delete_relation.assert_called_once_with(123, 'rel-1')

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_create_no_id_prints_warning(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'target_id': 456}]

        rr = {
            'action_taken': 'created',
            'target_name': 'Bob',
            'target_id': 456,
        }
        revert_relation_result(123, rr, client)

        client.delete_relation.assert_not_called()

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_update_restores_previous(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'id': 'rel-1', 'target_id': 456, 'relation': 'Friend', 'attitude': 80}]

        rr = {
            'action_taken': 'updated',
            'target_name': 'Bob',
            'target_id': 456,
            'previous_relation': {'relation': 'Acquaintance', 'attitude': None},
        }
        revert_relation_result(123, rr, client)

        client.update_relation.assert_called_once_with(123, 'rel-1', relation='Acquaintance', attitude=None)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_delete_recreates(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = []

        rr = {
            'action_taken': 'deleted',
            'target_name': 'Bob',
            'target_id': 456,
            'previous_relation': {'relation': 'Friend', 'attitude': 80},
        }
        revert_relation_result(123, rr, client)

        client.create_relation.assert_called_once_with(123, 456, 'Friend', 80)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_delete_skips_if_already_exists(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'id': 'rel-2', 'target_id': 456, 'relation': 'Friend', 'attitude': 80}]

        rr = {
            'action_taken': 'deleted',
            'target_name': 'Bob',
            'target_id': 456,
            'previous_relation': {'relation': 'Friend', 'attitude': 80},
        }
        revert_relation_result(123, rr, client)

        client.create_relation.assert_not_called()

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_shared_memo_fetches_owner_relations_once(self, MockClient):
        """A per-run rels_memo lets repeated relation results on the same
        owner share a single get_relations fetch."""
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        # No matching relation for either target: nothing to undo, so no
        # mutation pops the memo and both results reuse one fetch.
        client.get_relations.return_value = [{'id': 'rel-x', 'target_id': 789}]
        memo = {}
        for target in (456, 457):
            revert_relation_result(
                123,
                {'action_taken': 'created', 'target_name': 'Bob', 'target_id': target},
                client,
                rels_memo=memo,
            )
        client.get_relations.assert_called_once_with(123)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_mutation_pops_memo_so_next_fetch_is_fresh(self, MockClient):
        """After any successful mutation the owner's cached list is dropped,
        so the next result re-fetches live state instead of stale data."""
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        # First fetch sees the created relation (undo it); after the delete
        # the memo pops, and the second fetch comes back empty.
        client.get_relations.side_effect = [[{'id': 'rel-1', 'target_id': 456}], []]
        memo = {}
        revert_relation_result(
            123, {'action_taken': 'created', 'target_name': 'Bob', 'target_id': 456}, client, rels_memo=memo
        )
        client.delete_relation.assert_called_once_with(123, 'rel-1')
        assert 123 not in memo  # popped after the mutation
        revert_relation_result(
            123, {'action_taken': 'created', 'target_name': 'Alice', 'target_id': 457}, client, rels_memo=memo
        )
        assert client.get_relations.call_count == 2  # re-fetched, not reused

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_no_memo_falls_back_to_per_call_fetch(self, MockClient):
        """Direct callers without a memo keep the old per-call behavior."""
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'id': 'rel-1', 'target_id': 456}]
        for _ in range(2):
            revert_relation_result(123, {'action_taken': 'created', 'target_name': 'Bob', 'target_id': 456}, client)
        assert client.get_relations.call_count == 2

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_uses_recorded_owner_id(self, MockClient):
        """Reciprocal changes are applied against the target's relations --
        undo must use the recorded owner_id, not the proposal's entity."""
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'id': 'rel-9', 'target_id': 101}]

        rr = {
            'action_taken': 'created',
            'target_name': 'Alice',
            'target_id': 101,
            'owner_id': 202,  # relation is owned by Bob, not the proposal entity
        }
        revert_relation_result(999, rr, client)

        client.get_relations.assert_called_once_with(202)
        client.delete_relation.assert_called_once_with(202, 'rel-9')

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_undo_falls_back_to_entity_id_without_owner(self, MockClient):
        """Batches recorded before owner_id existed still undo correctly."""
        from kanka_wiki_updater.cli.revert import revert_relation_result

        client = MagicMock()
        client.get_relations.return_value = [{'id': 'rel-1', 'target_id': 456}]

        rr = {
            'action_taken': 'created',
            'target_name': 'Bob',
            'target_id': 456,
        }
        revert_relation_result(123, rr, client)

        client.get_relations.assert_called_once_with(123)
        client.delete_relation.assert_called_once_with(123, 'rel-1')


class TestRevertUpdateEntry:
    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_restores_synopsis_and_reverses_relations(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_update_entry

        client = MagicMock()
        client.get_relations.return_value = []
        entry = {
            'entity_name': 'Alice',
            'entity_kind': 'character',
            'entity_id': 123,
            'entity_local_id': 123,
            'previous_entry': 'Old synopsis',
            'source_journal': 'Session 1',
            'relation_results': [
                {
                    'action_taken': 'created',
                    'target_name': 'Bob',
                    'target_id': 456,
                }
            ],
        }

        revert_update_entry(entry, client)

        client.update_entity_entry.assert_called_with('characters', 123, 'Old synopsis')

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_prefers_previous_entry_full_to_preserve_citations(self, MockClient):
        """previous_entry has [journal:N|...] tags stripped (UI diff);
        reverting must restore the verbatim previous_entry_full instead."""
        from kanka_wiki_updater.cli.revert import revert_update_entry

        client = MagicMock()
        client.get_relations.return_value = []
        full = '[journal:700|<i>Old Session</i>] Old synopsis. [/journal]'
        entry = {
            'entity_name': 'Alice',
            'entity_kind': 'character',
            'entity_id': 123,
            'entity_local_id': 123,
            'previous_entry': 'Old synopsis.',  # stripped variant
            'previous_entry_full': full,
            'source_journal': 'Session 1',
        }

        revert_update_entry(entry, client)

        client.update_entity_entry.assert_called_with('characters', 123, full)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_falls_back_to_previous_entry_for_old_batches(self, MockClient):
        """Batches recorded before previous_entry_full existed still revert."""
        from kanka_wiki_updater.cli.revert import revert_update_entry

        client = MagicMock()
        client.get_relations.return_value = []
        entry = {
            'entity_name': 'Alice',
            'entity_kind': 'character',
            'entity_id': 123,
            'entity_local_id': 123,
            'previous_entry': 'Old synopsis',
            'source_journal': 'Session 1',
        }

        revert_update_entry(entry, client)

        client.update_entity_entry.assert_called_with('characters', 123, 'Old synopsis')


class TestRevertNewEntityEntry:
    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_deletes_character(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_new_entity_entry

        client = MagicMock()
        entry = {
            'entity_name': 'Bob',
            'created_kind': 'character',
            'created_local_id': 789,
        }

        revert_new_entity_entry(entry, client)

        client.delete_entity.assert_called_once_with('character', 789)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_deletes_location(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_new_entity_entry

        client = MagicMock()
        entry = {
            'entity_name': 'Waterdeep',
            'created_kind': 'location',
            'created_local_id': 999,
        }

        revert_new_entity_entry(entry, client)

        client.delete_entity.assert_called_once_with('location', 999)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_deletes_organization(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_new_entity_entry

        client = MagicMock()
        entry = {
            'entity_name': 'Zhentarim',
            'created_kind': 'organization',
            'created_local_id': 111,
        }

        revert_new_entity_entry(entry, client)

        client.delete_entity.assert_called_once_with('organization', 111)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_deletes_creature(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_new_entity_entry

        client = MagicMock()
        entry = {
            'entity_name': 'Grick',
            'created_kind': 'creature',
            'created_local_id': 222,
        }

        revert_new_entity_entry(entry, client)

        client.delete_entity.assert_called_once_with('creature', 222)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_unknown_kind_prints_warning(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_new_entity_entry
        from kanka_wiki_updater.core.kanka_client import KankaError

        client = MagicMock()
        # delete_entity resolves the endpoint itself, so an unknown kind
        # surfaces as KankaError from the client, not a missing dict entry.
        client.delete_entity.side_effect = KankaError('Unknown entity kind: deity')
        entry = {
            'entity_name': 'Mystery',
            'created_kind': 'deity',
            'created_local_id': 333,
        }

        revert_new_entity_entry(entry, client)

        client.delete_entity.assert_called_once_with('deity', 333)

    @patch('kanka_wiki_updater.cli.revert.KankaClient')
    def test_no_record_prints_warning(self, MockClient):
        from kanka_wiki_updater.cli.revert import revert_new_entity_entry

        client = MagicMock()
        entry = {
            'entity_name': 'Unknown',
            'created_kind': None,
            'created_local_id': None,
        }

        revert_new_entity_entry(entry, client)

        client.delete_entity.assert_not_called()


class TestCollectJournalBatches:
    """Journal grouping of unreverted applied batches."""

    def _update_entry(self, name, local_id, journal_id=None, title=None):
        entry = {
            'proposal_type': 'update',
            'entity_name': name,
            'entity_kind': 'character',
            'entity_id': local_id,
            'entity_local_id': local_id,
            'previous_entry': 'Old',
        }
        if journal_id is not None:
            entry['_journal_id'] = journal_id
        if title is not None:
            entry['source_journal'] = title
        return entry

    def test_groups_batches_by_journal_and_counts(self, state_db):
        from kanka_wiki_updater.cli.revert import collect_journal_batches
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._update_entry('A1', 1, 101, 'Session A')])
        state_mod.log_applied_batch([self._update_entry('B1', 2, 202, 'Session B')])
        state_mod.log_applied_batch([self._update_entry('A2', 3, 101, 'Session A')])

        groups = collect_journal_batches()
        assert set(groups) == {'101', '202'}
        assert groups['101']['change_count'] == 2
        assert len(groups['101']['batches']) == 2
        assert groups['101']['title'] == 'Session A'
        assert groups['101']['journal_id'] == '101'
        assert groups['202']['change_count'] == 1

    def test_entries_are_in_application_order_oldest_first(self, state_db):
        from kanka_wiki_updater.cli.revert import collect_journal_batches
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._update_entry('Old', 1, 101, 'S')])
        state_mod.log_applied_batch([self._update_entry('New', 2, 101, 'S')])

        group = collect_journal_batches('101')['101']
        names = [e['entity_name'] for e in group['entries']]
        assert names == ['Old', 'New']

    def test_legacy_entries_fall_back_to_title(self, state_db):
        from kanka_wiki_updater.cli.revert import collect_journal_batches
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._update_entry('L', 9, None, 'Old Session')])

        groups = collect_journal_batches()
        assert list(groups) == ['Old Session']
        assert groups['Old Session']['journal_id'] is None
        # Narrowing by title works too
        assert 'Old Session' in collect_journal_batches('Old Session')

    def test_entries_without_journal_are_excluded(self, state_db):
        from kanka_wiki_updater.cli.revert import collect_journal_batches
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._update_entry('Orphan', 5)])

        assert collect_journal_batches() == {}

    def test_unknown_key_returns_empty(self, state_db):
        from kanka_wiki_updater.cli.revert import collect_journal_batches

        assert collect_journal_batches('999') == {}

    def test_reverted_batches_are_ignored(self, state_db):
        from kanka_wiki_updater.cli.revert import collect_journal_batches
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._update_entry('R', 7, 303, 'Done')])
        batch = state_mod.get_last_applied_batch()
        state_mod.mark_batch_reverted(batch['run_id'])

        assert collect_journal_batches() == {}


class TestRevertJournal:
    def _entry(self, name, local_id, journal_id=101, title='Session A'):
        return {
            'proposal_type': 'update',
            'entity_name': name,
            'entity_kind': 'character',
            'entity_id': local_id,
            'entity_local_id': local_id,
            'previous_entry': f'Old text for {name}',
            '_journal_id': journal_id,
            'source_journal': title,
        }

    def test_reverts_newest_first_and_marks_batches(self, state_db):
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry('Old', 1)])
        state_mod.log_applied_batch([self._entry('New', 2)])

        client = MagicMock()
        result = revert_journal('101', client)

        called = [c.args[1] for c in client.update_entity_entry.call_args_list]
        assert called == [2, 1]  # newest batch first
        assert client.update_entity_entry.call_args_list[0].args[2] == 'Old text for New'
        assert result['failed'] == 0
        assert len(result['results']) == 2
        assert len(result['reverted_batches']) == 2
        assert state_mod.get_last_applied_batch() is None

    def test_purges_proposals_and_unmarks_journal(self, state_db, seed_queue):
        """Revert deletes the journal's queue proposals and un-marks it as
        processed so the next sync regenerates fresh ones."""
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod
        from kanka_wiki_updater.review.queue_manager import load_queue

        state_mod.log_applied_batch([self._entry('A', 1)])
        state_mod.mark_journal_processed(101, title='Session A')
        seed_queue(
            [
                {'entity_name': 'A', 'status': 'applied', '_journal_id': 101, 'source_journal': 'Session A'},
                {'entity_name': 'X', 'status': 'pending', '_journal_id': 202, 'source_journal': 'Other'},
            ]
        )

        client = MagicMock()
        result = revert_journal('101', client)

        assert result['proposals_removed'] == 1
        assert result['journal_unmarked'] is True
        assert 101 not in state_mod.get_processed_journal_ids()
        remaining = [p['entity_name'] for p in load_queue()['proposals']]
        assert remaining == ['X']

    def test_unmarks_even_when_entry_revert_fails(self, state_db):
        """Failed reverts still un-mark: re-syncing is the recovery path."""
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry('Boom', 2)])
        state_mod.mark_journal_processed(101, title='Session A')

        client = MagicMock()
        client.update_entity_entry.side_effect = RuntimeError('api down')

        result = revert_journal('101', client)

        assert result['failed'] == 1
        assert result['journal_unmarked'] is True
        assert 101 not in state_mod.get_processed_journal_ids()

    def test_unmarks_by_title_for_legacy_title_only_journal(self, state_db):
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        entry = self._entry('A', 1, journal_id=None, title='Old Session')
        state_mod.log_applied_batch([entry])
        state_mod.mark_journal_processed(555, title='Old Session')

        client = MagicMock()
        result = revert_journal('Old Session', client)

        assert result['journal_unmarked'] is True
        assert 555 not in state_mod.get_processed_journal_ids()

    def test_collect_captures_messages_per_entry(self, state_db):
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry('A', 1)])

        client = MagicMock()
        result = revert_journal('101', client, collect=True)

        assert result['failed'] == 0
        assert result['results'][0]['entity_name'] == 'A'
        assert any('A' in m for m in result['results'][0]['messages'])
        # No stray output on stdout when collecting
        assert result['title'] == 'Session A'

    def _entry_with_missing_relation(self, name='A', local_id=1):
        entry = self._entry(name, local_id)
        entry['relation_results'] = [
            {'action_taken': 'created', 'target_id': 9, 'target_name': 'Bob', 'owner_id': local_id}
        ]
        return entry

    def test_collect_captures_structured_warnings(self, state_db):
        """Soft warnings (e.g. a relation already gone) land in each item's
        'warnings' list as plain messages -- the web route must not scrape
        '!' prefixes out of captured output."""
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry_with_missing_relation()])

        client = MagicMock()
        client.get_relations.return_value = []  # the relation is already gone
        result = revert_journal('101', client, collect=True)

        assert result['failed'] == 0
        item = result['results'][0]
        assert len(item['warnings']) == 1
        assert item['warnings'][0].startswith("Couldn't find the relation -> Bob to remove")
        assert not any(w.startswith('!') for w in item['warnings'])

    def test_warning_still_prints_in_cli_mode(self, state_db, capsys):
        """CLI mode output is unchanged: warnings still print with the '!' marker."""
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry_with_missing_relation()])

        client = MagicMock()
        client.get_relations.return_value = []
        revert_journal('101', client)

        out = capsys.readouterr().out
        assert "! Couldn't find the relation -> Bob to remove" in out

    def test_failing_entry_is_recorded_but_others_continue(self, state_db):
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch(
            [
                self._entry('Ok', 1),
                self._entry('Boom', 2),
            ]
        )

        client = MagicMock()
        client.update_entity_entry.side_effect = lambda kind, lid, text: (
            (_ for _ in ()).throw(RuntimeError('api down')) if lid == 2 else None
        )

        result = revert_journal('101', client, collect=True)

        assert result['failed'] == 1
        by_name = {r['entity_name']: r for r in result['results']}
        assert by_name['Boom']['ok'] is False
        assert by_name['Ok']['ok'] is True
        # Batch is still marked reverted so the CLI doesn't loop on it
        assert state_mod.get_last_applied_batch() is None

    def test_unknown_journal_is_noop(self, state_db):
        from kanka_wiki_updater.cli.revert import revert_journal

        client = MagicMock()
        result = revert_journal('nope', client)

        assert result['results'] == []
        assert result['reverted_batches'] == []
        client.update_entity_entry.assert_not_called()

    def test_on_progress_emits_start_and_done_per_entry(self, state_db):
        """on_progress receives entry_start/entry_done per entry with
        index/total/name/kind payloads, newest batch first."""
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry('Old', 1)])
        state_mod.log_applied_batch([self._entry('New', 2)])

        events = []
        client = MagicMock()
        result = revert_journal('101', client, on_progress=lambda phase, payload: events.append((phase, payload)))

        assert result['failed'] == 0
        assert [(p, d['entity_name']) for p, d in events] == [
            ('entry_start', 'New'),
            ('entry_done', 'New'),
            ('entry_start', 'Old'),
            ('entry_done', 'Old'),
        ]
        start_new, done_new, start_old, done_old = (d for _, d in events)
        assert start_new['index'] == 1
        assert start_new['total'] == 2
        assert done_new['index'] == 1
        assert done_new['ok'] is True
        assert done_new['warnings'] == []
        assert done_new['kind'] == 'character'
        assert done_new['proposal_type'] == 'update'
        assert start_old['index'] == 2
        assert done_old['index'] == 2
        assert done_old['ok'] is True

    def test_on_progress_marks_failed_entry(self, state_db):
        """A failing entry still emits entry_done with ok=False; the run continues."""
        from kanka_wiki_updater.cli.revert import revert_journal
        from kanka_wiki_updater.core import state as state_mod

        state_mod.log_applied_batch([self._entry('Ok', 1)])
        state_mod.log_applied_batch([self._entry('Boom', 2)])

        client = MagicMock()
        client.update_entity_entry.side_effect = lambda kind, lid, text: (
            (_ for _ in ()).throw(RuntimeError('api down')) if lid == 2 else None
        )
        events = []
        result = revert_journal('101', client, on_progress=lambda phase, payload: events.append((phase, payload)))

        assert result['failed'] == 1
        assert len(events) == 4  # two entries, start + done each
        dones = [d for p, d in events if p == 'entry_done']
        by_name = {d['entity_name']: d for d in dones}
        assert by_name['Boom']['ok'] is False
        assert by_name['Ok']['ok'] is True


class TestPurgeJournalProposals:
    def test_deletes_all_statuses_from_that_journal(self, state_db, seed_queue):
        from kanka_wiki_updater.cli.revert import purge_journal_proposals
        from kanka_wiki_updater.review.queue_manager import load_queue

        seed_queue(
            [
                {'entity_name': 'A', 'status': 'applied', '_journal_id': 101, 'source_journal': 'S'},
                {'entity_name': 'B', 'status': 'applied', '_journal_id': 202, 'source_journal': 'T'},
                {'entity_name': 'C', 'status': 'rejected', '_journal_id': 101, 'source_journal': 'S'},
                {'entity_name': 'D', 'status': 'pending', '_journal_id': 101, 'source_journal': 'S'},
            ]
        )

        assert purge_journal_proposals('101') == 3

        remaining = [p['entity_name'] for p in load_queue()['proposals']]
        assert remaining == ['B']

    def test_matches_by_title_for_legacy_entries(self, state_db, seed_queue):
        from kanka_wiki_updater.cli.revert import purge_journal_proposals
        from kanka_wiki_updater.review.queue_manager import load_queue

        seed_queue(
            [
                {'entity_name': 'A', 'status': 'pending', 'source_journal': 'Old Session'},
                {'entity_name': 'B', 'status': 'pending', '_journal_id': 202},
            ]
        )

        assert purge_journal_proposals('Old Session') == 1
        remaining = [p['entity_name'] for p in load_queue()['proposals']]
        assert remaining == ['B']

    def test_no_match_returns_zero(self, state_db, seed_queue):
        from kanka_wiki_updater.cli.revert import purge_journal_proposals

        seed_queue(
            [
                {'entity_name': 'A', 'status': 'applied', '_journal_id': 101},
            ]
        )

        assert purge_journal_proposals('999') == 0


class TestMainFlow:
    """Test the main() CLI flow using a real DB."""

    def test_no_batch_prints_message(self, state_db):
        from kanka_wiki_updater.core import state as state_mod

        assert state_mod.get_last_applied_batch() is None

        with (
            patch('builtins.input', return_value='n'),
            patch('kanka_wiki_updater.cli.revert.KankaClient') as MockClient,
        ):
            from kanka_wiki_updater.cli.revert import main

            main()

        MockClient.return_value.update_entity_entry.assert_not_called()

    def test_user_cancel_does_nothing(self, state_db):
        from kanka_wiki_updater.core import state as state_mod

        batch_entries = [
            {
                'proposal_type': 'update',
                'entity_name': 'Alice',
                'entity_kind': 'character',
                'entity_local_id': 1,
                'previous_entry': 'Old',
                'source_journal': 'S1',
            },
        ]
        state_mod.log_applied_batch(batch_entries)

        with (
            patch('builtins.input', return_value='n'),
            patch('kanka_wiki_updater.cli.revert.KankaClient') as MockClient,
        ):
            from kanka_wiki_updater.cli.revert import main

            main()

        MockClient.return_value.update_entity_entry.assert_not_called()

    def test_reverts_updates_before_new_entities(self, state_db):
        from kanka_wiki_updater.core import state as state_mod

        batch_entries = [
            {
                'proposal_type': 'new_entity',
                'entity_name': 'Bob',
                'created_kind': 'character',
                'created_local_id': 999,
            },
            {
                'proposal_type': 'update',
                'entity_name': 'Alice',
                'entity_kind': 'character',
                'entity_local_id': 1,
                'previous_entry': 'Old',
                'source_journal': 'S1',
            },
        ]
        state_mod.log_applied_batch(batch_entries)

        # Verify batch is stored and retrievable
        batch = state_mod.get_last_applied_batch()
        assert batch is not None
        assert len(batch['entries']) == 2

        with (
            patch('builtins.input', return_value='y'),
            patch('kanka_wiki_updater.cli.revert.KankaClient') as MockClient,
        ):
            client_inst = MagicMock()
            MockClient.return_value = client_inst

            from kanka_wiki_updater.cli.revert import main

            main()

        # After revert, the batch should be marked reverted (get_last_applied_batch returns None)
        assert state_mod.get_last_applied_batch() is None

    def test_revert_marks_batch_as_reverted(self, state_db):
        """After revert, get_last_applied_batch should return None for a single-batch scenario."""
        from kanka_wiki_updater.core import state as state_mod

        batch_entries = [
            {
                'proposal_type': 'update',
                'entity_name': 'Alice',
                'entity_kind': 'character',
                'entity_local_id': 1,
                'previous_entry': 'Old',
                'source_journal': 'S1',
            },
        ]
        state_mod.log_applied_batch(batch_entries)

        with (
            patch('builtins.input', return_value='y'),
            patch('kanka_wiki_updater.cli.revert.KankaClient') as MockClient,
        ):
            client_inst = MagicMock()
            MockClient.return_value = client_inst

            from kanka_wiki_updater.cli.revert import main

            main()

        # After revert, the batch should be marked reverted
        assert state_mod.get_last_applied_batch() is None
