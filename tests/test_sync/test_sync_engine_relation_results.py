"""Tests for sync_engine.apply_proposal — recording what was applied.

The revert tooling (cli/revert.py) reads ``proposal['relation_results']``
and the ``created_*`` keys that apply_proposal writes back into the proposal
dict. These tests pin down that recording contract.
"""

from unittest.mock import MagicMock

import pytest


def make_client(existing_relations=None):
    """KankaClient mock with Alice (101) and Bob (102) in the index."""
    client = MagicMock()
    client.get_characters.return_value = [
        {'id': 1, 'entity_id': 101, 'name': 'Alice', 'entry': '', 'relations': []},
        {'id': 2, 'entity_id': 102, 'name': 'Bob', 'entry': '', 'relations': []},
    ]
    client.get_locations.return_value = []
    client.get_relations.return_value = existing_relations or []
    return client


def update_proposal(**overrides):
    proposal = {
        'proposal_type': 'update',
        'entity_name': 'Alice',
        'entity_kind': 'character',
        'entity_id': 101,
        'entity_local_id': 1,
        'proposed_entry': '<p>New synopsis.</p>',
        'relation_changes': [],
    }
    proposal.update(overrides)
    return proposal


class TestRelationResultsRecording:
    def test_create_relation_is_recorded(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(
            relation_changes=[
                {'action': 'create', 'relation': 'Friend of', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.create_relation.assert_called_once_with(101, 102, 'Friend of', 50)
        assert proposal['relation_results'] == [
            {
                'action_taken': 'created',
                'target_id': 102,
                'target_name': 'Bob',
                'owner_id': 101,
                'previous_relation': None,
            }
        ]

    def test_update_relation_records_previous_fields(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client(
            existing_relations=[
                {'id': 5, 'target_id': 102, 'relation': 'Acquaintance', 'attitude': 10},
            ]
        )
        proposal = update_proposal(
            relation_changes=[
                {'action': 'update', 'relation': 'Friend of', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.update_relation.assert_called_once_with(101, 5, relation='Friend of', attitude=50)
        assert proposal['relation_results'] == [
            {
                'action_taken': 'updated',
                'target_id': 102,
                'target_name': 'Bob',
                'owner_id': 101,
                'previous_relation': {'relation': 'Acquaintance', 'attitude': 10},
            }
        ]

    def test_delete_relation_records_previous_fields(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client(
            existing_relations=[
                {'id': 5, 'target_id': 102, 'relation': 'Friend of', 'attitude': 50},
            ]
        )
        proposal = update_proposal(
            relation_changes=[
                {'action': 'delete', 'target_name': 'Bob'},
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.delete_relation.assert_called_once_with(101, 5)
        assert proposal['relation_results'] == [
            {
                'action_taken': 'deleted',
                'target_id': 102,
                'target_name': 'Bob',
                'owner_id': 101,
                'previous_relation': {'relation': 'Friend of', 'attitude': 50},
            }
        ]

    def test_reciprocal_change_records_the_actual_owner(self):
        """System-generated reciprocals are applied against the *target's*
        relations -- the recorded owner_id must reflect that, or the revert
        tooling would look for the relation on the wrong entity."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(
            relation_changes=[
                {
                    'action': 'create',
                    'relation': 'Commands',
                    'target_name': 'Alice',
                    'attitude': None,
                    'owner_name': 'Bob',
                },
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.create_relation.assert_called_once_with(102, 101, 'Commands', None)
        assert proposal['relation_results'] == [
            {
                'action_taken': 'created',
                'target_id': 101,
                'target_name': 'Alice',
                'owner_id': 102,  # Bob owns the relation, not the proposal's entity
                'previous_relation': None,
            }
        ]

    def test_failed_relation_is_not_recorded(self):
        """Only successfully applied changes land in relation_results."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_relation.side_effect = RuntimeError('HTTP 409')
        proposal = update_proposal(
            relation_changes=[
                {'action': 'create', 'relation': 'Friend of', 'target_name': 'Bob'},
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'relation_results' not in proposal

    def test_no_relation_changes_leaves_key_absent(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal()

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        assert 'relation_results' not in proposal


class TestNewEntityCreationRecording:
    def test_created_keys_are_recorded(self):
        """revert_new_entity_entry needs created_kind/created_local_id."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_character.return_value = {
            'data': {'id': 77, 'entity_id': 999, 'name': 'New Guy', 'entry': ''},
        }
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'New Guy',
            'suggested_type': 'character',
            'draft_entry': '<p>A newcomer.</p>',
        }

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        assert proposal['created_local_id'] == 77
        assert proposal['created_kind'] == 'character'
        assert proposal['created_entity_id'] == 999

    @pytest.mark.parametrize(
        'kind,method',
        [
            ('organization', 'create_organization'),
            ('creature', 'create_creature'),
        ],
    )
    def test_non_character_kinds_record_created_keys(self, kind, method):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        getattr(client, method).return_value = {
            'data': {'id': 88, 'entity_id': 555, 'name': 'X', 'entry': ''},
        }
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'X',
            'suggested_type': kind,
            'draft_entry': '',
        }

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        assert proposal['created_local_id'] == 88
        assert proposal['created_kind'] == kind
