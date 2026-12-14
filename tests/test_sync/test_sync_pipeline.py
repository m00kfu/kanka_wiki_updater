"""Tests for sync pipeline pure functions."""

from kanka_wiki_updater.core.entity_match import build_entity_index
from kanka_wiki_updater.sync.ingest_journal import (
    apply_relation_changes_locally,
    find_mentioned_entities,
    journal_sort_key,
)
from kanka_wiki_updater.sync.synopsis_generator import (
    _is_known_entity,
    relation_summary,
)

# --- build_entity_index tests (Task 9) ---


def test_build_entity_index_characters():
    client_data = [
        {
            'entity_id': 123,
            'id': 456,
            'name': 'Alice',
            'entry': 'A brave warrior.',
            'relations': [],
        }
    ]

    class MockClient:
        def get_characters(self):
            return client_data

        def get_locations(self):
            return []

        def get_organizations(self):
            return []

        def get_creatures(self):
            return []

    index = build_entity_index(MockClient())
    assert 123 in index
    assert index[123]['kind'] == 'character'
    assert index[123]['local_id'] == 456
    assert index[123]['name'] == 'Alice'


def test_build_entity_index_locations():
    client_data = [
        {
            'entity_id': 789,
            'id': 101,
            'name': 'Waterdeep',
            'entry': 'A coastal city.',
            'relations': [],
        }
    ]

    class MockClient:
        def get_characters(self):
            return []

        def get_locations(self):
            return client_data

        def get_organizations(self):
            return []

        def get_creatures(self):
            return []

    index = build_entity_index(MockClient())
    assert 789 in index
    assert index[789]['kind'] == 'location'


def test_build_entity_index_empty():
    class MockClient:
        def get_characters(self):
            return []

        def get_locations(self):
            return []

        def get_organizations(self):
            return []

        def get_creatures(self):
            return []

    index = build_entity_index(MockClient())
    assert len(index) == 0


def test_build_entity_index_missing_entry():
    class MockClient:
        def get_characters(self):
            return [{'entity_id': 1, 'id': 2, 'name': 'Bob', 'relations': []}]

        def get_locations(self):
            return []

        def get_organizations(self):
            return []

        def get_creatures(self):
            return []

    index = build_entity_index(MockClient())
    assert index[1]['entry'] == ''


def test_build_entity_index_missing_relations():
    class MockClient:
        def get_characters(self):
            return [{'entity_id': 1, 'id': 2, 'name': 'Bob', 'entry': 'Test'}]

        def get_locations(self):
            return []

        def get_organizations(self):
            return []

        def get_creatures(self):
            return []

    index = build_entity_index(MockClient())
    assert index[1]['relations'] == []


# --- relation_summary tests (Task 9) ---


def test_relation_summary_empty():
    result = relation_summary([], {})
    assert result == '(none on record)'


def test_relation_summary_with_relations():
    entity_data = {'name': 'Bob'}
    index = {456: entity_data}
    relations = [
        {'target_id': 456, 'relation': 'Sworn enemy', 'attitude': -80},
    ]
    result = relation_summary(relations, index)
    assert 'Sworn enemy' in result
    assert 'Bob' in result
    assert '-80' in result


def test_relation_summary_missing_target():
    index = {}
    relations = [
        {'target_id': 999, 'relation': 'Friend', 'attitude': 50},
    ]
    result = relation_summary(relations, index)
    assert 'entity #None' in result


def test_relation_summary_multiple():
    entity1 = {'name': 'Alice'}
    entity2 = {'name': 'Bob'}
    index = {1: entity1, 2: entity2}
    relations = [
        {'target_id': 1, 'relation': 'Friend', 'attitude': 80},
        {'target_id': 2, 'relation': 'Enemy', 'attitude': -60},
    ]
    result = relation_summary(relations, index)
    lines = result.split('\n')
    assert len(lines) == 2


def test_relation_summary_none_attitude():
    entity_data = {'name': 'Alice'}
    index = {1: entity_data}
    relations = [{'target_id': 1, 'relation': 'Acquaintance', 'attitude': None}]
    result = relation_summary(relations, index)
    assert 'None' in result


# --- find_mentioned_entities tests (Task 9) ---


def test_find_mentioned_entities_linked_only():
    text = '[character:123|Alice] went to [location:456|Castle]'
    entity1 = {'kind': 'character', 'name': 'Alice'}
    entity2 = {'kind': 'location', 'name': 'Castle'}
    index = {123: entity1, 456: entity2}
    result = find_mentioned_entities(text, index)
    assert 123 in result
    assert 456 in result


def test_find_mentioned_entities_no_links():
    text = 'Someone went somewhere'
    entity_data = {'kind': 'character', 'name': 'Alice'}
    index = {123: entity_data}
    result = find_mentioned_entities(text, index)
    assert len(result) == 0


def test_find_mentioned_entities_fuzzy_match():
    text = 'Alice went to the castle'
    entity_data = {'kind': 'character', 'name': 'Alice'}
    index = {123: entity_data}
    result = find_mentioned_entities(text, index)
    assert 123 in result


def test_find_mentioned_entities_filters_unknown():
    text = '[entity:999|Unknown]'
    entity_data = {'kind': 'character', 'name': 'Alice'}
    index = {123: entity_data}
    result = find_mentioned_entities(text, index)
    assert 999 not in result


def test_find_mentioned_entities_empty_text():
    entity_data = {'kind': 'character', 'name': 'Alice'}
    result = find_mentioned_entities('', {123: entity_data})
    assert len(result) == 0


# --- journal_sort_key tests (Task 10) ---


def test_journal_sort_key_gregorian_date():
    j = {'date': '2024-06-15', 'created_at': '2024-06-15T10:00:00'}
    result = journal_sort_key(j)
    assert result[0] == 0
    assert result[1] == 2024


def test_journal_sort_key_custom_calendar():
    j = {'calendar_year': 5, 'calendar_month': 3, 'calendar_day': 12}
    result = journal_sort_key(j)
    assert result[0] == 0
    assert result[1] == 5


def test_journal_sort_key_fallback_to_created_at():
    j = {'created_at': '2024-06-15T10:00:00'}
    result = journal_sort_key(j)
    assert result[0] == 1


def test_journal_sort_key_date_over_created():
    j_dated = {'date': '2024-06-15', 'created_at': '2024-07-01T10:00:00'}
    j_undated = {'created_at': '2024-06-10T10:00:00'}

    key_dated = journal_sort_key(j_dated)
    key_undated = journal_sort_key(j_undated)

    assert key_dated < key_undated


def test_journal_sort_key_empty_date():
    j = {'date': '', 'created_at': '2024-06-15T10:00:00'}
    result = journal_sort_key(j)
    assert result[0] == 1


def test_journal_sort_key_no_date_or_created():
    j = {}
    result = journal_sort_key(j)
    assert result[0] == 1
    assert result[4] == ''


# --- apply_relation_changes_locally tests (Task 10) ---


def test_apply_relation_changes_locally_create():
    index = {
        123: {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'relations': []},
        456: {'name': 'Bob'},
    }
    name_to_id = {'Bob': 456}

    apply_relation_changes_locally(
        123,
        [{'action': 'create', 'target_name': 'Bob', 'relation': 'Friend'}],
        index,
        name_to_id,
    )

    assert len(index[123]['relations']) == 1
    assert index[123]['relations'][0]['target_id'] == 456


def test_apply_relation_changes_locally_update():
    index = {
        123: {
            'kind': 'character',
            'local_id': 1,
            'name': 'Alice',
            'relations': [{'target_id': 456, 'relation': 'Acquaintance', 'attitude': None}],
        },
        456: {'name': 'Bob'},
    }
    name_to_id = {'Bob': 456}

    apply_relation_changes_locally(
        123,
        [{'action': 'update', 'target_name': 'Bob', 'relation': 'Friend', 'attitude': 80}],
        index,
        name_to_id,
    )

    rel = index[123]['relations'][0]
    assert rel['relation'] == 'Friend'
    assert rel['attitude'] == 80


def test_apply_relation_changes_locally_delete():
    index = {
        123: {
            'kind': 'character',
            'local_id': 1,
            'name': 'Alice',
            'relations': [{'target_id': 456, 'relation': 'Friend'}],
        },
        456: {'name': 'Bob'},
    }
    name_to_id = {'Bob': 456}

    apply_relation_changes_locally(
        123,
        [{'action': 'delete', 'target_name': 'Bob'}],
        index,
        name_to_id,
    )

    assert len(index[123]['relations']) == 0


def test_apply_relation_changes_locally_unknown_target():
    index = {123: {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'relations': []}}
    name_to_id = {}

    apply_relation_changes_locally(
        123,
        [{'action': 'create', 'target_name': 'Unknown', 'relation': 'Friend'}],
        index,
        name_to_id,
    )

    assert len(index[123]['relations']) == 0


def test_apply_relation_changes_locally_empty_changes():
    index = {123: {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'relations': []}}
    apply_relation_changes_locally(123, [], index, {})
    assert len(index[123]['relations']) == 0


# --- _is_known_entity tests (Task 15: filter false-positive new entities) ---


def test_is_known_entity_exact_match():
    assert _is_known_entity('Alice', ['alice', 'Bob', 'Castle']) is True
    assert _is_known_entity('ALICE', ['alice', 'Bob', 'Castle']) is True


def test_is_known_entity_substring_in_known_name():
    # Suggestion "Aerendyl" matches known entity "Aerendyl Stonehand"
    assert _is_known_entity('Aerendyl', ['Aerendyl Stonehand', 'Bob']) is True


def test_is_known_entity_known_name_is_substring_of_suggestion():
    # Suggestion "Aerendyl Stonehand the Great" contains known name "Aerendyl Stonehand"
    assert _is_known_entity('Aerendyl Stonehand the Great', ['Aerendyl Stonehand']) is True


def test_is_known_entity_fuzzy_first_word_match():
    # First-word fuzzy match: "Aerendel" vs "Aerendyl" are very close
    assert _is_known_entity('Aerendel', ['Aerendyl', 'Bob the Bard']) is True


def test_is_known_entity_no_match():
    assert _is_known_entity('Zephyr Stormwind', ['Alice', 'Waterdeep', 'Bob']) is False


def test_is_known_entity_empty_name():
    assert _is_known_entity('', ['Alice']) is False


def test_is_known_entity_short_suggestion_skipped_for_substring_and_fuzzy():
    # Short suggestions skip fuzzy matching to avoid false positives, but
    # exact match still works. Substring checks are also skipped for very
    # short names (< 4 chars) since they'd be substrings of many names.
    assert _is_known_entity('A', ['Alice', 'Bob']) is False  # single char -- too short even for substring
    assert _is_known_entity('Of', ['Officer', 'Waterdeep']) is False  # too short for fuzzy


def test_is_known_entity_case_insensitive():
    assert _is_known_entity('WATERDEEP', ['waterdeep']) is True
    assert _is_known_entity('waterdeep', ['Waterdeep']) is True


def test_is_known_entity_full_name_fuzzy_match():
    # Full-name fuzzy matching catches near-misses where neither name is a
    # substring of the other but they share significant overlap.
    # "Aerendel Stoneclaw" vs "Lord Aerendyl" differ in second word, ratio ~0.45
    assert _is_known_entity('Aerendel Stoneclaw', ['Lord Aerendyl']) is False
    # But "Aerendel Stormwind" vs "Aerendyl Stormwind" share most chars (ratio ~0.89)
    assert _is_known_entity('Aerendel Stormwind', ['Aerendyl Stormwind']) is True


def test_is_known_entity_unicode_accent_normalization():
    # Accented names should match their unaccented equivalents.
    assert _is_known_entity('Jose', ['Jos\u00e9']) is True
    assert _is_known_entity('Jos\u00e9', ['Jose']) is True


def test_is_known_entity_trailing_space_in_known_name():
    # Trailing/leading whitespace in known names should not prevent matching.
    assert _is_known_entity('Aerendyl', [' Aerendyl ']) is True
    assert _is_known_entity('  Aerendyl  ', ['Aerendyl']) is True


def test_is_known_entity_partial_name_is_substring():
    # A suggestion that is a substring of an existing entity name should match.
    assert _is_known_entity('Stonehand', ['Aerendyl Stonehand']) is True
    assert _is_known_entity('Aerendel', ['Lord Aerendyl']) is False  # not a substring, fuzzy < threshold


# --- propose_update truncation flag tests (Task 16: truncated output detection) ---


def test_propose_update_truncated_flag():
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'entry': 'Old synopsis.', 'relations': []}

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
            'truncated': True,  # LLM hit token limit
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result['truncated'] is True


def test_propose_update_records_previous_entry_full_with_citations():
    """previous_entry feeds the UI diff with citation tags stripped, but
    previous_entry_full must keep the verbatim Kanka text so the revert
    tooling doesn't wipe existing [journal:N|...] citations."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    old_entry = '[journal:700|<i>Old Session</i>] Old synopsis. [/journal]'
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': old_entry,
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': old_entry + ' New paragraph.',
            'change_summary': '',
            'relation_changes': [],
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert '[journal:700' not in result['previous_entry']  # stripped for diff
    assert result['previous_entry_full'] == old_entry  # verbatim for revert


def test_propose_update_not_truncated():
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'entry': 'Old synopsis.', 'relations': []}

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert 'truncated' not in result or result['truncated'] is False


def test_propose_new_entity_truncation_heuristic():
    from unittest.mock import patch

    from kanka_wiki_updater.sync.ingest_journal import propose_new_entities

    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }

    with patch('kanka_wiki_updater.sync.ingest_journal.chat_json') as mock_chat:
        mock_chat.return_value = {
            'new_entities': [
                {'name': 'Zara', 'suggested_type': 'character', 'draft_entry': 'A mysterious figure,', 'reason': ''},
                {'name': 'Bob', 'suggested_type': 'location', 'draft_entry': 'A nice place.', 'reason': ''},
            ]
        }

        results = propose_new_entities(journal, set())

    # First entry ends with comma → truncated heuristic triggers
    assert results[0]['truncated'] is True
    # Second entry ends with period → not truncated
    assert 'truncated' not in results[1] or results[1].get('truncated') is False


def test_propose_new_entities_masks_existing_entity_links():
    """Existing wiki links like [character:123456|R] must NOT be suggested as new entities.

    The display-name portion ('R') should be masked so the LLM sees only
    '[character:123456]' and does not propose a new character named 'R'.
    """
    from unittest.mock import patch

    from kanka_wiki_updater.sync.ingest_journal import propose_new_entities

    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'The party met [character:123456|R] at the inn.',
        'created_at': '2024-01-02T10:00:00',
    }

    with patch('kanka_wiki_updater.sync.ingest_journal.chat_json') as mock_chat:
        # The LLM is mocked to return what it *would* have suggested.
        # Without masking, the raw text contains '[character:123456|R]'
        # and the LLM might suggest 'R' as a new character.
        mock_chat.return_value = {
            'new_entities': [
                # draft_entry must be non-empty: propose_new_entities skips
                # candidates with no actual content (covered by its own test below).
                {
                    'name': 'Rezmir',
                    'suggested_type': 'character',
                    'draft_entry': 'A reclusive mountain hermit.',
                    'reason': '',
                },
            ],
        }

        results = propose_new_entities(journal, set())

    # The LLM received masked text '[character:123456]' not '[character:123456|R]',
    # so it should NOT have suggested 'R'. It suggested 'Rezmir' which is fine.
    names = [r['entity_name'] for r in results]
    assert 'R' not in names
    assert 'Rezmir' in names

    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'entry': 'Old synopsis.', 'relations': []}

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result['_journal_id'] == 789


def test_propose_new_entities_skips_empty_draft_entry():
    """Candidates with no draft content are skipped — they'd queue empty proposals.

    This filter is why the masking test above must give its mock a non-empty
    draft_entry; without a test of its own the behavior could change silently.
    """
    from unittest.mock import patch

    from kanka_wiki_updater.sync.ingest_journal import propose_new_entities

    journal = {
        'id': 790,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'The party found an old map.',
        'created_at': '2024-01-02T10:00:00',
    }

    with patch('kanka_wiki_updater.sync.ingest_journal.chat_json') as mock_chat:
        mock_chat.return_value = {
            'new_entities': [
                {'name': 'NoDraft', 'suggested_type': 'character', 'draft_entry': '', 'reason': ''},
                {'name': 'HasDraft', 'suggested_type': 'character', 'draft_entry': 'A traveler.', 'reason': ''},
            ],
        }
        results = propose_new_entities(journal, set())

    names = [r['entity_name'] for r in results]
    assert 'NoDraft' not in names
    assert 'HasDraft' in names


# --- _is_new_info and journal link injection tests (Task 3) ---


def test_propose_update_injects_journal_link_when_new_info():
    """When LLM adds a journal tag to new content, it passes through unchanged."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session 1: The Beginning',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': 'Old synopsis.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM includes the journal tag directly in its output (Rule 7).
        mock_chat.return_value = {
            'updated_entry': '[journal:9431667|Session 1: The Beginning] New synopsis about Alice.',
            'change_summary': 'Added new info',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    # Journal tag from LLM output passes through as-is.
    assert '[journal:9431667|<i>Session 1: The Beginning</i>]' in result['proposed_entry']


def test_propose_update_injects_journal_link_before_last_paragraph():
    """When LLM adds a journal tag to new content at the end, it passes through unchanged."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session 1: The Beginning',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': '<p>Old content.</p>',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM returns old content + new paragraph at end with journal tag.
        mock_chat.return_value = {
            'updated_entry': (
                '<p>Old content about Alice.</p>\n\n[journal:9431667|Session 1: The Beginning] '
                'Following her adventures, Alice retired.'
            ),
            'change_summary': 'Added retirement info',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    proposed = result['proposed_entry']
    # Journal tag from LLM output passes through as-is.
    assert '[journal:9431667|<i>Session 1: The Beginning</i>]' in proposed
    # Old content should NOT start with a journal link.
    assert not proposed.startswith('[journal')
    # New content (retirement) should be present after the journal link.
    assert 'retired' in proposed


def test_propose_update_injects_journal_link_at_new_info_start():
    """When LLM adds a journal tag to paragraph 2 (middle), it passes through unchanged."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session 2: The Middle',
        'date': '2024-01-08',
        'entry': 'Alice found a magic sword.',
        'created_at': '2024-01-09T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': '<p>Alice was a brave adventurer.</p>\n\nShe explored the dark cave.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM keeps old para 1, adds new info in para 2 (tagged), then has para 3 (old).
        mock_chat.return_value = {
            'updated_entry': (
                '<p>Alice was a brave adventurer.</p>\n\n[journal:9431667|Session 2: The Middle] '
                'She found the magic sword and wielded it bravely.\n\nShe explored the dark cave.'
            ),
            'change_summary': 'Added sword acquisition',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    proposed = result['proposed_entry']
    # Journal link from LLM output passes through as-is.
    assert '[journal:9431667|<i>Session 2: The Middle</i>]' in proposed
    # Paragraph 1 should not have a journal link.
    first_para = proposed.split('\n\n')[0]
    assert 'brave adventurer' in first_para.lower() and '[journal:' not in first_para
    # Journal paragraph should contain the new sword info.
    paras = proposed.split('\n\n')
    journal_para_idx = next(i for i, p in enumerate(paras) if '[journal:' in p)
    assert 'sword' in paras[journal_para_idx].lower()


def test_propose_update_multi_new_paragraph_indices_injects_at_each():
    """When LLM adds journal tags to multiple paragraphs, they all pass through."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session: Multi-Index',
        'date': '2024-01-01',
        'entry': 'Alice fought a dragon.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': '<p>Alice was a brave adventurer.</p>\n\nShe explored the dark cave.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM returns 3 paragraphs, each tagged where it added new info.
        mock_chat.return_value = {
            'updated_entry': (
                '[journal:9431667|Session: Multi-Index] Alice slew the dragon and was hailed a hero.'
                '\n\nShe explored the dark cave.'
                '\n\n[journal:9431667|Session: Multi-Index] She went on more adventures.'
            ),
            'change_summary': 'Added dragon slaying',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    proposed = result['proposed_entry']
    # Two journal tags from LLM output pass through as-is.
    count = proposed.count('[journal:')
    assert count == 2, f'Expected 2 [journal: links but found {count} in:\n{proposed}'
    paras = proposed.split('\n\n')
    # Paragraph 0 (dragon slaying) and paragraph 2 (more adventures) have tags.
    assert '[journal:9431667|<i>Session: Multi-Index</i>]' in paras[0]
    assert 'dragon' in paras[0].lower()
    assert '[journal:9431667|<i>Session: Multi-Index</i>]' in paras[2]
    assert 'adventures' in paras[2].lower()


def test_propose_update_consecutive_indices_only_first_tagged():
    """When LLM adds a journal tag to only the first of consecutive new paragraphs, it passes through."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session: Warehouse',
        'date': '2024-01-01',
        'entry': 'New events at the warehouse.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'organisation',
        'local_id': 5,
        'name': 'The Guild',
        'entry': 'Old synopsis text.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM adds a journal tag to only the first paragraph (Rule 7: one tag per contiguous block).
        mock_chat.return_value = {
            'updated_entry': (
                '[journal:9431667|Session: Warehouse] <p>The Guild is a criminal organization.</p>\n\n'
                'They control the underworld.\n\n'
                'Their leader is feared by all.\n\n'
                '[journal:9431667|Session: Warehouse] New raids have expanded their territory.'
            ),
            'change_summary': 'Updated Guild info',
            '_is_new_info': True,
        }

        result = propose_update(5, entity, journal, {5: {'name': 'The Guild'}})

    assert result is not None
    proposed = result['proposed_entry']
    paras = proposed.split('\n\n')
    # LLM added one tag at the start of the consecutive block and one for the separate paragraph.
    count = proposed.count('[journal:')
    assert count == 2, f'Expected 2 [journal: links but found {count} in:\n{proposed}'
    assert '[journal:' in paras[0]
    # Paragraphs 1 and 2 are untagged continuation.
    assert '[journal:' not in paras[1], f'Para 1 should be untagged: {paras[1]}'
    assert '[journal:' not in paras[2], f'Para 2 should be untagged: {paras[2]}'
    # Last paragraph has its own tag.
    assert '[journal:' in paras[3]


def test_propose_update_gap_in_indices_creates_two_tags():
    """When LLM adds tags to separate blocks, they all pass through unchanged."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session: Warehouse',
        'date': '2024-01-01',
        'entry': 'New events at the warehouse.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'organisation',
        'local_id': 5,
        'name': 'The Guild',
        'entry': 'Old synopsis text.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM adds one tag at the start of block 0-2 and another for separate para 3.
        mock_chat.return_value = {
            'updated_entry': (
                '[journal:9431667|Session: Warehouse] <p>The Guild is a criminal organization.</p>\n\n'
                'They control the underworld.\n\n'
                'Their leader is feared by all.\n\n'
                '[journal:9431667|Session: Warehouse] New raids have expanded their territory.'
            ),
            'change_summary': 'Updated Guild info',
            '_is_new_info': True,
        }

        result = propose_update(5, entity, journal, {5: {'name': 'The Guild'}})

    assert result is not None
    proposed = result['proposed_entry']
    paras = proposed.split('\n\n')
    # Two tags from LLM output pass through as-is.
    count = proposed.count('[journal:')
    assert count == 2, f'Expected 2 [journal: links but found {count} in:\n{proposed}'
    assert '[journal:' in paras[0]
    assert '[journal:' not in paras[1], f'Para 1 should be untagged: {paras[1]}'
    assert '[journal:' not in paras[2], f'Para 2 should be untagged: {paras[2]}'
    assert '[journal:' in paras[3]


def test_propose_update_no_journal_link_when_not_new_info():
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'name': 'Session 1',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': 'Old synopsis.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis about Alice.',
            'change_summary': 'Rephrased',
            '_is_new_info': False,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    assert '[journal:' not in result['proposed_entry']


def test_propose_update_no_journal_link_when_missing_field():
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'name': 'Session 1',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': 'Old synopsis.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM output without _is_new_info field (backward compat)
        mock_chat.return_value = {
            'updated_entry': 'New synopsis about Alice.',
            'change_summary': 'Added info',
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    assert '[journal:' not in result['proposed_entry']


def test_propose_update_sanitize_journal_name_special_chars():
    """When LLM sanitizes special chars from journal name, the tag passes through unchanged."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session | Special ] Name',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': 'Old synopsis.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM sanitizes pipe/bracket from the name (as it should per Rule 7).
        mock_chat.return_value = {
            'updated_entry': '[journal:9431667|Session Special Name] New synopsis about Alice.',
            'change_summary': 'Added info',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    # Journal tag from LLM output passes through as-is (whitespace normalized).
    assert '[journal:9431667|Session Special Name]' in result['proposed_entry']


def test_propose_update_strips_existing_journal_tags_before_inject():
    """Existing [journal:N|...] tags from the LLM pass through unchanged — no stripping or re-injection."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session: Test',
        'date': '2024-01-01',
        'entry': 'Alice fought a dragon.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': '<p>Alice was a brave adventurer.</p>',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM includes existing journal tag from a previous session (preserved per Rule 7).
        mock_chat.return_value = {
            'updated_entry': (
                '[journal:12345|Old Session] Alice slew the dragon and was hailed a hero.'
                '\n\nShe explored the dark cave.'
            ),
            'change_summary': 'Added dragon slaying',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    proposed = result['proposed_entry']
    # The LLM's existing tag passes through unchanged — no stripping or re-injection.
    count = proposed.count('[journal:')
    assert count == 1, f'Expected 1 [journal: link but found {count} in:\n{proposed}'
    paras = proposed.split('\n\n')
    # The first paragraph retains the original journal tag from the LLM.
    assert '[journal:12345|Old Session]' in paras[0]
    assert 'dragon' in paras[0].lower()


def test_propose_update_preserves_existing_journal_tag_on_rephrased_content():
    """When LLM echoes back old tagged content with an existing journal tag,
    the existing tag should NOT be replaced with a new one from the current session."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session: New Adventure',
        'date': '2024-01-01',
        'entry': 'Alice explored the sewers and found a hidden treasure.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        # Old synopsis with an existing journal tag from a previous sync
        'entry': (
            '[journal:9431667|Old Session] Alice explored the underground tunnels beneath the city.'
            '\n\nShe is brave and courageous.'
        ),
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM echoes back old tagged content, keeping the existing journal tag.
        # The LLM flags index 0 as new info but doesn't strip the existing tag.
        mock_chat.return_value = {
            'updated_entry': (
                '[journal:9431667|Old Session] Alice explored the underground tunnels beneath the city.'
                '\n\nShe is brave and courageous.'
            ),
            'change_summary': 'Added info',
            '_is_new_info': True,
            'new_paragraph_indices': [0],
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    proposed = result['proposed_entry']
    paras = proposed.split('\n\n')
    # Both paragraphs should be preserved exactly as the LLM echoed them back.
    # Paragraph 0 has an old journal tag — it stays unchanged (not replaced).
    assert '[journal:9431667|Old Session]' in paras[0]
    count = proposed.count('[journal:')
    assert count == 1, f'Expected exactly 1 [journal: link but found {count} in:\n{proposed}'


def test_propose_update_preserves_old_journal_tag_on_fuzzy_matched_rephrase():
    """When LLM rephrases old tagged content and preserves the existing journal tag,
    that tag must survive unchanged. The code no longer strips journal links from
    LLM output — they pass through as-is, and new session tags are only injected at
    untagged flagged positions.

    The old fuzzy-match preservation was removed because it injected tags at wrong
    positions; the LLM's system-prompt rules handle tag preservation correctly."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session: New Adventure',
        'date': '2024-01-01',
        'entry': 'Alice found a hidden treasure in the sewers.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        # Old synopsis with an existing journal tag — second paragraph
        'entry': (
            'Alice is a brave adventurer.\n\n[journal:9431667|Previous Session] '
            'Alice explored the underground tunnels beneath the city and found treasure.'
        ),
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM rephrases old tagged content (para 2) AND preserves its existing journal tag.
        # Flags it as new info at index 1 — but since the tag is already there, we don't
        # inject a duplicate. The old tag passes through unchanged.
        mock_chat.return_value = {
            'updated_entry': (
                'Alice is a brave adventurer.\n\n[journal:9431667|Previous Session] '
                'She explored the underground tunnels beneath the city and found treasure.'
            ),
            'change_summary': 'Added info',
            '_is_new_info': True,
            # LLM says index 1 has new info — but it already carries the old tag.
            'new_paragraph_indices': [1],
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    proposed = result['proposed_entry']
    # The second paragraph should keep the OLD tag (9431667|Previous Session) — no duplicate.
    assert '[journal:9431667|Previous Session]' in proposed, f'Expected preserved old tag in:\n{proposed}'
    count = proposed.count('[journal:')
    # Should have exactly 1 journal link (old tag preserved, no new one injected)
    assert count == 1, f'Expected 1 [journal: link but found {count} in:\n{proposed}'


def test_build_prompts_display_name_fallback_on_long_entry():
    """When journal['name'] is excessively long (looks like entry content),
    fall back to 'Session <ref>' for the display name."""
    from kanka_wiki_updater.sync.synopsis_generator import _build_prompts

    journal = {
        'id': 789,
        'entity_id': 9466673,
        # Simulates a Kanka journal where the name field accidentally contains
        # entry body text (e.g. >120 chars).
        'name': (
            'While the rest of the party traveled east of [location:9419635|Phandalin] toward '
            "[location:9419630|Peacely], Gladio remained away to assist with his family's farming."
        ),
        'date': '2024-01-01',
        'entry': 'Gladio helped on the farm.',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Gladio',
        'entry': 'Old synopsis.',
    }

    session_text, user_prompt = _build_prompts(1, entity, journal, {})

    assert session_text is not None
    # The display name should be the fallback, NOT the long entry text.
    assert '[journal:9466673|<i>Session 9466673</i>]' in user_prompt


def test_build_prompts_display_name_fallback_on_empty_name():
    """When journal['name'] is empty or whitespace, fall back to session ref."""
    from kanka_wiki_updater.sync.synopsis_generator import _build_prompts

    for bad_name in ['', '   ', '\t\n']:
        journal = {
            'id': 789,
            'entity_id': 12345,
            'name': bad_name,
            'entry': 'Test content.',
        }
        entity = {'kind': 'character', 'local_id': 1, 'name': 'Bob', 'entry': ''}

        session_text, user_prompt = _build_prompts(1, entity, journal, {})
        assert session_text is not None
        assert '[journal:12345|<i>Session 12345</i>]' in user_prompt


def test_build_prompts_display_name_passes_short_valid_name():
    """Short, non-empty journal names pass through unchanged."""
    from kanka_wiki_updater.sync.synopsis_generator import _build_prompts

    journal = {
        'id': 789,
        'entity_id': 12345,
        'name': 'Week 3 Recap',
        'entry': 'Test content.',
    }
    entity = {'kind': 'character', 'local_id': 1, 'name': 'Bob', 'entry': ''}

    _, user_prompt = _build_prompts(1, entity, journal, {})
    assert '[journal:12345|<i>Week 3 Recap</i>]' in user_prompt


def test_trailing_space_after_journal_tag_injected():
    """When LLM omits space after journal tag, _inject_journal_italics adds one."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session 5',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': 'Old synopsis.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM output has NO space after the closing bracket.
        mock_chat.return_value = {
            'updated_entry': '[journal:9431667|Session 5]New synopsis about Alice.',
            'change_summary': 'Added new info',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    # Should have exactly one space between </i>] and "New"
    assert '[journal:9431667|<i>Session 5</i>] New synopsis' in result['proposed_entry']


def test_trailing_space_after_deduplicated_journal_tag():
    """When deduplication removes a duplicate tag, space is preserved after the retained one."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import propose_update

    journal = {
        'id': 789,
        'entity_id': 9431667,
        'name': 'Session 5',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {
        'kind': 'character',
        'local_id': 1,
        'name': 'Alice',
        'entry': 'Old synopsis.',
        'relations': [],
    }

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        # LLM echoes the same tag on two consecutive paragraphs with no space.
        mock_chat.return_value = {
            'updated_entry': (
                '[journal:9431667|Session 5]Alice saved the day.\n\n[journal:9431667|Session 5]She also found a sword.'
            ),
            'change_summary': 'Added new info',
            '_is_new_info': True,
        }

        result = propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    assert result is not None
    # After deduplication the second paragraph should have no tag but content
    # with a space after the first tag's closing bracket.
    proposed = result['proposed_entry']
    assert '[journal:9431667|<i>Session 5</i>] Alice saved' in proposed


# --- Reviewer-override (force) prompt tests ---


def _force_test_fixtures():
    journal = {
        'id': 789,
        'name': 'Session note',
        'date': '2024-01-01',
        'entry': 'Alice saved the day.',
        'created_at': '2024-01-02T10:00:00',
    }
    entity = {'kind': 'character', 'local_id': 1, 'name': 'Alice', 'entry': 'Old synopsis.', 'relations': []}
    return entity, journal


def test_resolve_entity_links_expands_id_only_links():
    """ID-only entity links gain display names; display-text links and unknown
    IDs are left untouched."""
    from kanka_wiki_updater.sync.synopsis_generator import _resolve_entity_links

    index = {
        9851063: {'name': 'Wigluf'},
        9851064: {'name': 'Hulda'},
        9423629: {'name': 'Orlum'},
    }
    text = (
        'two stone giants—[character:9851063] and [character:9851064]—plus '
        '[character:9423629|Orlum] stays, and [character:99999999] unknown.'
    )
    result = _resolve_entity_links(text, index)
    assert '[character:9851063|Wigluf]' in result
    assert '[character:9851064|Hulda]' in result
    # Links that already carry display text are untouched.
    assert '[character:9423629|Orlum]' in result
    # Unknown IDs are left as-is.
    assert '[character:99999999]' in result
    # String-keyed indexes also work.
    assert '[character:9851063|Wigluf]' in _resolve_entity_links('[character:9851063]', {'9851063': {'name': 'Wigluf'}})
    # Falsy index / empty text pass through.
    assert _resolve_entity_links('[character:1]', None) == '[character:1]'
    assert _resolve_entity_links('', index) == ''


def test_build_prompts_expands_id_only_links_in_session_text():
    """The LLM prompt shows the entity's name even when the journal links it
    by ID only (the Hulda/Wigluf 'no mention' bug)."""
    from kanka_wiki_updater.sync.synopsis_generator import _build_prompts

    journal = {
        'id': 187848,
        'entity_id': 187848,
        'name': '2026-07-25 - Too Many Cooks in the Kitchen',
        'date': '2026-07-25',
        'entry': 'they encounter two stone giants—[character:9851064] —sorting herbs',
    }
    entity = {'kind': 'character', 'local_id': 2548787, 'entity_id': 9851064, 'name': 'Hulda', 'entry': ''}
    index = {9851064: {'name': 'Hulda'}}

    session_text, user_prompt = _build_prompts(9851064, entity, journal, index)

    assert '[character:9851064|Hulda]' in session_text
    assert 'Hulda' in user_prompt


def test_propose_update_force_appends_reviewer_override_note():
    """force=True appends the gentle reviewer-override note to the prompt."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import (
        _REVIEWER_OVERRIDE_NOTE,
        _REVIEWER_OVERRIDE_NOTE_NO_SYNOPSIS,
        propose_update,
    )

    entity, journal = _force_test_fixtures()

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
        }
        propose_update(1, entity, journal, {1: {'name': 'Alice'}}, force=True)

    user_prompt = mock_chat.call_args_list[0].args[1]
    assert _REVIEWER_OVERRIDE_NOTE in user_prompt
    # Entity HAS a synopsis, so the no-synopsis variant must not be used.
    assert _REVIEWER_OVERRIDE_NOTE_NO_SYNOPSIS not in user_prompt


def test_force_empty_entry_uses_no_synopsis_override_note():
    """An entity with no synopsis yet + force gets the stricter note that
    explicitly overrides the system prompt's Rule 1 relevance filter."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import (
        _REVIEWER_OVERRIDE_NOTE,
        _REVIEWER_OVERRIDE_NOTE_NO_SYNOPSIS,
        propose_update,
    )

    entity, journal = _force_test_fixtures()
    entity['entry'] = ''  # newly introduced character, empty synopsis

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
        }
        propose_update(1, entity, journal, {1: {'name': 'Alice'}}, force=True)

    user_prompt = mock_chat.call_args_list[0].args[1]
    assert _REVIEWER_OVERRIDE_NOTE_NO_SYNOPSIS in user_prompt
    # The generic note must not also be appended.
    assert _REVIEWER_OVERRIDE_NOTE not in user_prompt
    # The prompt still shows the empty-synopsis placeholder.
    assert '(no synopsis yet)' in user_prompt


def test_propose_update_without_force_has_no_override_note():
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import (
        _REVIEWER_OVERRIDE_NOTE,
        propose_update,
    )

    entity, journal = _force_test_fixtures()

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
        }
        propose_update(1, entity, journal, {1: {'name': 'Alice'}})

    user_prompt = mock_chat.call_args_list[0].args[1]
    assert _REVIEWER_OVERRIDE_NOTE not in user_prompt


def test_build_synopsis_proposal_force_flag_reaches_prompt():
    """The force flag is honoured on the direct build_synopsis_proposal path."""
    from unittest.mock import patch

    from kanka_wiki_updater.sync.synopsis_generator import (
        _REVIEWER_OVERRIDE_NOTE,
        build_synopsis_proposal,
    )

    entity, journal = _force_test_fixtures()

    with patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = {
            'updated_entry': 'New synopsis.',
            'change_summary': '',
            'relation_changes': [],
        }
        build_synopsis_proposal(1, entity, journal, {1: {'name': 'Alice'}}, force=True)

    user_prompt = mock_chat.call_args_list[0].args[1]
    assert _REVIEWER_OVERRIDE_NOTE in user_prompt
