"""Contract tests for the caller-supplied ``index`` parameter (audit item 5).

The regeneration paths used to rebuild the full entity index (paginated,
throttled per-kind fetches) on every call.  They now accept an optional
``index`` and skip the build when one is supplied, so the review web can route
them through the TTL-cached shared index instead.  These tests pin the core
contract: **a passed index means no per-kind list fetch and no index rebuild.**
"""

from unittest import mock as umock

from kanka_wiki_updater.sync import synopsis_generator as sg

JOURNAL = {'id': 5, 'name': 'Session 5', 'entry': 'Gorth appeared.', 'date': '2026-01-01'}
NEW_ENTITY_PROPOSAL = {'proposal_type': 'new_entity', 'entity_name': 'Newbie'}
SUPPLIED_INDEX = {
    9: {'name': 'Existing One', 'entry': '', 'relations': []},
    10: {'name': 'Existing Two', 'entry': '', 'relations': []},
}


def _row(local_id, entity_id, name):
    return {'id': local_id, 'entity_id': entity_id, 'name': name, 'entry': '', 'relations': []}


def _make_kind_client():
    client = umock.MagicMock()
    client.get_characters.return_value = [_row(1, 101, 'Alice')]
    client.get_locations.return_value = [_row(2, 102, 'Ravia')]
    client.get_organizations.return_value = [_row(3, 103, 'Gorth')]
    client.get_creatures.return_value = [_row(4, 104, 'Wyrm')]
    return client


# --- _regenerate_new_entity --------------------------------------------------


def test_new_entity_passed_index_skips_kind_list_fetch():
    """A caller-supplied index short-circuits the paginated per-kind build:
    no get_characters/get_locations/... calls, and the prompt uses the
    supplied names (not the ones a fresh build would return)."""
    client = _make_kind_client()
    captured = []

    def fake_chat_json(system_prompt, user_prompt, max_tokens=None):
        captured.append(user_prompt)
        return {'new_entities': [{'name': 'Newbie', 'draft_entry': '<p>draft</p>', 'reason': 'r'}]}

    with umock.patch.object(sg, 'chat_json', side_effect=fake_chat_json):
        result = sg._regenerate_new_entity(
            client, dict(NEW_ENTITY_PROPOSAL), JOURNAL, regen_max=1000, index=dict(SUPPLIED_INDEX)
        )

    assert result['ok'] is True
    client.get_characters.assert_not_called()
    client.get_locations.assert_not_called()
    client.get_organizations.assert_not_called()
    client.get_creatures.assert_not_called()
    prompt = captured[0]
    assert '- Existing One' in prompt
    assert '- Existing Two' in prompt
    assert '- Alice' not in prompt  # the fresh-build index was never consulted


def test_new_entity_index_none_still_builds():
    """Backward compat: with no index supplied, the per-kind build runs."""
    client = _make_kind_client()
    captured = []

    def fake_chat_json(system_prompt, user_prompt, max_tokens=None):
        captured.append(user_prompt)
        return {'new_entities': [{'name': 'Newbie', 'draft_entry': '<p>draft</p>', 'reason': 'r'}]}

    with umock.patch.object(sg, 'chat_json', side_effect=fake_chat_json):
        result = sg._regenerate_new_entity(client, dict(NEW_ENTITY_PROPOSAL), JOURNAL, regen_max=1000)

    assert result['ok'] is True
    client.get_characters.assert_called_once()
    assert '- Alice' in captured[0]


# --- _regenerate_update ------------------------------------------------------


def test_update_passed_index_skips_build_and_is_used():
    """_regenerate_update must use the caller-supplied index for relation
    resolution instead of rebuilding the wiki."""
    client = umock.MagicMock()
    client.fetch_by_kind.return_value = [_row(55, 999, 'Hulda')]
    build_mock = umock.MagicMock()
    captured = {}

    def fake_build(entity_id, entity, src_journal, idx, **kwargs):
        captured['idx'] = idx
        return {'proposed_entry': 'new', 'change_summary': 'c', 'relation_changes': [], 'uncertain': []}

    proposal = {
        'proposal_type': 'update',
        'entity_id': 999,
        'entity_local_id': 55,
        'entity_kind': 'characters',
        'entity_name': 'Hulda',
    }

    with (
        umock.patch.object(sg, 'build_entity_index', build_mock),
        umock.patch.object(sg, 'build_synopsis_proposal', side_effect=fake_build),
    ):
        result = sg._regenerate_update(client, proposal, JOURNAL, regen_max=1000, index=dict(SUPPLIED_INDEX))

    assert result['ok'] is True
    build_mock.assert_not_called()
    assert captured['idx'] == SUPPLIED_INDEX


def test_update_index_none_still_builds():
    """Backward compat: no index supplied ⇒ the build runs and is passed on."""
    client = umock.MagicMock()
    client.fetch_by_kind.return_value = [_row(55, 999, 'Hulda')]
    built_index = {999: {'name': 'Hulda'}}
    captured = {}

    def fake_build(entity_id, entity, src_journal, idx, **kwargs):
        captured['idx'] = idx
        return {'proposed_entry': 'new', 'change_summary': 'c', 'relation_changes': [], 'uncertain': []}

    proposal = {
        'proposal_type': 'update',
        'entity_id': 999,
        'entity_local_id': 55,
        'entity_kind': 'characters',
        'entity_name': 'Hulda',
    }

    with (
        umock.patch.object(sg, 'build_entity_index', return_value=built_index),
        umock.patch.object(sg, 'build_synopsis_proposal', side_effect=fake_build),
    ):
        result = sg._regenerate_update(client, proposal, JOURNAL, regen_max=1000)

    assert result['ok'] is True
    assert captured['idx'] is built_index


# --- regenerate_skipped_entity ----------------------------------------------


def test_skipped_passed_index_skips_build():
    """regenerate_skipped_entity must not rebuild the index when one is given."""
    client = umock.MagicMock()
    client.get_journals.return_value = [JOURNAL]
    build_mock = umock.MagicMock()

    with (
        umock.patch.object(sg, 'build_entity_index', build_mock),
        umock.patch(
            'kanka_wiki_updater.sync.ingest_journal.find_mentioned_entities',
            return_value=[1],
        ),
        umock.patch('kanka_wiki_updater.sync.relation_types.RelationTypeTracker'),
        umock.patch.object(sg, 'build_synopsis_proposal', return_value={'proposal_type': 'update'}),
    ):
        result = sg.regenerate_skipped_entity(
            client, journal_name='Session 5', entity_name='Hulda', index={1: {'name': 'Hulda'}}
        )

    assert result['status'] == 'queued'
    build_mock.assert_not_called()


def test_skipped_index_none_still_builds():
    """Backward compat: no index supplied ⇒ the build runs."""
    client = umock.MagicMock()
    client.get_journals.return_value = [JOURNAL]

    with (
        umock.patch.object(sg, 'build_entity_index', return_value={1: {'name': 'Hulda'}}),
        umock.patch(
            'kanka_wiki_updater.sync.ingest_journal.find_mentioned_entities',
            return_value=[1],
        ),
        umock.patch('kanka_wiki_updater.sync.relation_types.RelationTypeTracker'),
        umock.patch.object(sg, 'build_synopsis_proposal', return_value={'proposal_type': 'update'}),
    ):
        result = sg.regenerate_skipped_entity(client, journal_name='Session 5', entity_name='Hulda')

    assert result['status'] == 'queued'
