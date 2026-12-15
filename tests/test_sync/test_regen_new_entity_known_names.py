"""Contract tests for the known-names list in ``_regenerate_new_entity``.

Audit item 4: the known-names list must cover all four entity kinds
(characters, locations, organizations, creatures) via the shared
``build_entity_index``, and a failing kind list must not abort regeneration.
"""

from unittest import mock as umock

from kanka_wiki_updater.sync import synopsis_generator as sg

JOURNAL = {'id': 5, 'name': 'Session 5', 'entry': 'Gorth appeared.', 'date': '2026-01-01'}
PROPOSAL = {'proposal_type': 'new_entity', 'entity_name': 'Newbie'}


def _row(local_id, entity_id, name):
    return {'id': local_id, 'entity_id': entity_id, 'name': name, 'entry': '', 'relations': []}


def _make_client(**overrides):
    client = umock.MagicMock()
    client.get_characters.return_value = [_row(1, 101, 'Alice')]
    client.get_locations.return_value = [_row(2, 102, 'Ravia')]
    client.get_organizations.return_value = [_row(3, 103, 'Gorth')]
    client.get_creatures.return_value = [_row(4, 104, 'Wyrm')]
    for key, value in overrides.items():
        setattr(client, f'get_{key}', value)
    return client


def _run(client, captured):
    """Call _regenerate_new_entity with chat_json patched to capture the prompt."""

    def fake_chat_json(system_prompt, user_prompt, max_tokens=None):
        captured.append(user_prompt)
        return {'new_entities': [{'name': 'Newbie', 'draft_entry': '<p>draft</p>', 'reason': 'r'}]}

    with umock.patch.object(sg, 'chat_json', side_effect=fake_chat_json):
        return sg._regenerate_new_entity(client, dict(PROPOSAL), JOURNAL, regen_max=1000)


def test_known_names_cover_all_four_kinds():
    """Organizations and creatures must reach the prompt, not just
    characters/locations."""
    client = _make_client()
    captured = []
    result = _run(client, captured)

    assert result['ok'] is True
    prompt = captured[0]
    for name in ('Alice', 'Ravia', 'Gorth', 'Wyrm'):
        assert f'- {name}' in prompt


def test_failing_kind_list_does_not_abort_regeneration():
    """A per-kind API failure is reported by build_entity_index but must not
    stop regeneration — the other kinds still reach the prompt."""
    client = _make_client(organizations=umock.MagicMock(side_effect=RuntimeError('net down')))
    captured = []
    result = _run(client, captured)

    assert result['ok'] is True
    prompt = captured[0]
    assert '- Alice' in prompt
    assert '- Gorth' not in prompt
