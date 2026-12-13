"""Tests for the new_entity retry guard in apply_proposal (bug H2).

A partial apply (entity created, a later phase failed) leaves ``created_*``
keys on the proposal; the web routes persist those and keep the proposal
pending, so a retry re-enters the ``new_entity`` branch.  Without a guard the
retry creates a SECOND entity in Kanka and orphans the first.  The branch must
reuse the recorded ``created_entity_id`` instead, and refuse to recreate when
the entity exists but its id was never readable.
"""

from unittest.mock import MagicMock


def make_client():
    """KankaClient mock with Alice (entity_id 101) in the index."""
    client = MagicMock()
    client.get_characters.return_value = [
        {'id': 1, 'entity_id': 101, 'name': 'Alice', 'entry': '<p>Live synopsis.</p>', 'relations': []},
    ]
    client.get_locations.return_value = []
    client.get_relations.return_value = []
    return client


def new_entity_proposal(**overrides):
    proposal = {
        'proposal_type': 'new_entity',
        'entity_name': 'Newcomer',
        'suggested_type': 'character',
        'draft_entry': '<p>Draft synopsis.</p>',
        'relation_changes': [],
    }
    proposal.update(overrides)
    return proposal


class TestRetryReusesCreatedEntity:
    def test_retry_with_created_entity_id_skips_creation(self):
        """Recorded created_entity_id → no create call, ok=True, reuse detail."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = new_entity_proposal(
            created_local_id=55,
            created_kind='character',
            created_entity_id=202,
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.create_character.assert_not_called()
        assert 'Reusing' in result['message']
        assert '202' in result['message']
        # The recorded id must not be overwritten by the retry.
        assert proposal['created_entity_id'] == 202

    def test_retry_reuses_id_for_relations(self):
        """Relations after a partial apply run against the recorded entity_id."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = new_entity_proposal(
            created_local_id=55,
            created_kind='character',
            created_entity_id=202,
            relation_changes=[
                {'action': 'create', 'target_name': 'Alice', 'relation': 'knows', 'attitude': 'neutral'},
            ],
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.create_character.assert_not_called()
        # Owner = the reused entity (202), target resolved via the index (Alice=101).
        client.create_relation.assert_called_once_with(202, 101, 'knows', 'neutral')


class TestIdUnreadableEdge:
    def test_created_local_id_without_entity_id_blocks_recreate(self):
        """Entity created but id unreadable → refuse to recreate, actionable error."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = new_entity_proposal(
            created_local_id=55,
            created_kind='character',
            created_entity_id=None,
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        client.create_character.assert_not_called()
        assert 'could not be read' in result['message']
        assert 'Newcomer' in result['message']
        assert result['warnings'] == []


class TestFirstAttemptUnaffected:
    def test_first_attempt_still_creates(self):
        """No created_* keys → creation proceeds exactly as before (regression)."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_character.return_value = {'data': {'id': 55, 'entity_id': 202}}
        proposal = new_entity_proposal()

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.create_character.assert_called_once_with('Newcomer', entry='<p>Draft synopsis.</p>')
        assert proposal['created_entity_id'] == 202
        assert proposal['created_local_id'] == 55
        assert proposal['created_kind'] == 'character'
