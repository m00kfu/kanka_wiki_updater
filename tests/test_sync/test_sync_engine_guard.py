"""Tests for the apply_proposal guard against empty-synopsis update proposals.

LLM failures queue retryable stubs with ``proposed_entry=''`` and an
``_llm_error`` flag (see ingest_journal).  Applying one would PATCH the empty
string and wipe the live synopsis on Kanka.  The guard at the top of
``apply_proposal`` must reject those before any API call.
"""

from unittest.mock import MagicMock


def make_client():
    """KankaClient mock with Alice (101) in the index."""
    client = MagicMock()
    client.get_characters.return_value = [
        {'id': 1, 'entity_id': 101, 'name': 'Alice', 'entry': '<p>Live synopsis.</p>', 'relations': []},
    ]
    client.get_locations.return_value = []
    client.get_relations.return_value = []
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


class TestEmptySynopsisGuard:
    def test_update_with_empty_entry_is_rejected(self):
        """LLM-error stub shape: empty proposed_entry → rejected, no API call."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(proposed_entry='', _llm_error='Connection refused')

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'Regenerate' in result['message']
        assert 'Alice' in result['message']
        client.update_entity_entry.assert_not_called()
        # Guard fires before the index build — no index-fetching calls either.
        client.get_characters.assert_not_called()

    def test_update_with_whitespace_only_entry_is_rejected(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(proposed_entry='   \n  ')

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'never generated' in result['message']
        client.update_entity_entry.assert_not_called()

    def test_update_with_llm_error_flag_is_rejected(self):
        """The _llm_error flag alone blocks, even with non-empty entry text."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(proposed_entry='<p>Typed by hand.</p>', _llm_error='boom')

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'boom' in result['message']
        client.update_entity_entry.assert_not_called()

    def test_result_contract_shape(self):
        """Rejected guard returns the standard failure dict."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        result = apply_proposal(client, update_proposal(proposed_entry=''), {})

        assert set(result.keys()) == {'ok', 'message', 'warnings', 'details'}
        assert result['warnings'] == []


class TestGuardDoesNotOverBlock:
    def test_normal_update_proceeds(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(proposed_entry='<p>New synopsis.</p>')

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.update_entity_entry.assert_called_once_with('characters', 1, '<p>New synopsis.</p>')

    def test_new_entity_with_empty_draft_still_creates(self):
        """Empty draft_entry is valid for new entities — guard is update-only."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_character.return_value = {'data': {'id': 55, 'entity_id': 202}}
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'Newcomer',
            'suggested_type': 'character',
            'draft_entry': '',
            'relation_changes': [],
        }

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.create_character.assert_called_once_with('Newcomer', entry='')

    def test_regenerated_stub_is_appliable(self):
        """After regeneration clears the flag and fills the entry, apply works."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(
            proposed_entry='<p>Regenerated synopsis.</p>',
            _llm_error='Connection refused',
        )
        # Simulate the regenerate route's merge: flag popped, entry filled.
        proposal.pop('_llm_error')

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        client.update_entity_entry.assert_called_once_with('characters', 1, '<p>Regenerated synopsis.</p>')


class TestSchemaValidationGuard:
    """apply_proposal rejects schema-invalid proposals before any API call."""

    def test_update_missing_required_key_is_rejected(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal()
        del proposal['entity_id']

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'invalid proposal schema' in result['message']
        assert any('entity_id' in d for d in result['details'])
        client.update_entity_entry.assert_not_called()
        client.get_characters.assert_not_called()

    def test_unknown_proposal_type_is_rejected(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = update_proposal(proposal_type='rebuilt')

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'invalid proposal schema' in result['message']
        client.update_entity_entry.assert_not_called()
        client.get_characters.assert_not_called()

    def test_new_entity_missing_draft_entry_is_rejected(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'New Guild',
            'suggested_type': 'organization',
            # draft_entry missing
        }

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'invalid proposal schema' in result['message']
        assert any('draft_entry' in d for d in result['details'])
        client.create_entity.assert_not_called()
        client.get_characters.assert_not_called()

    def test_bare_llm_error_stub_is_rejected(self):
        """A bare ``{'_llm_error': ...}`` stub (no proposal_type) never applies."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        result = apply_proposal(client, {'_llm_error': 'boom'}, {})

        assert result['ok'] is False
        assert 'invalid proposal schema' in result['message']
        client.update_entity_entry.assert_not_called()
        client.get_characters.assert_not_called()
