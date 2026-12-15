"""Tests for the proposal schema module (S-N2).

Covers the TypedDict constructors, the LLM-error stub helper, and
``validate_proposal``.  Consumer migrations (ingest/sync_engine/routes) get
their tests in the producer/consumer steps of the plan.
"""

import pytest

from kanka_wiki_updater.sync.proposals import (
    APPLY_RESULT_KEYS,
    build_journal_url,
    is_llm_error_stub,
    make_error_proposal,
    make_new_entity_proposal,
    validate_proposal,
)
from kanka_wiki_updater.sync.sync_events import PROPOSAL_STATUS_PENDING, PROPOSAL_TYPE_NEW_ENTITY, PROPOSAL_TYPE_UPDATE


@pytest.fixture(autouse=True)
def _campaign_id(monkeypatch):
    import kanka_wiki_updater.core.config as config

    monkeypatch.setattr(config, 'KANKA_CAMPAIGN_ID', '42')


# ---------------------------------------------------------------------------
# Constructors
# ---------------------------------------------------------------------------


def test_make_new_entity_proposal_carry_all_keys():
    journal = {'id': 7, 'name': 'Session 1'}
    p = make_new_entity_proposal(
        name='New Guild',
        suggested_type='organization',
        draft_entry='A merchants guild.',
        reason='Mentioned repeatedly',
        journal=journal,
    )
    assert p['proposal_type'] == PROPOSAL_TYPE_NEW_ENTITY
    assert p['entity_name'] == 'New Guild'
    assert p['suggested_type'] == 'organization'
    assert p['draft_entry'] == 'A merchants guild.'
    assert p['reason'] == 'Mentioned repeatedly'
    assert p['source_journal'] == 'Session 1'
    assert p['_journal_id'] == 7
    assert p['_source_journal_url'] == 'https://app.kanka.io/campaigns/42/journal/7'
    assert p['status'] == PROPOSAL_STATUS_PENDING
    assert p['truncated'] is False


def test_make_new_entity_proposal_truncated_flag():
    p = make_new_entity_proposal(
        name='X',
        suggested_type='character',
        draft_entry='a long story that trails off,',
        reason='',
        journal={'id': 1, 'name': 'J'},
    )
    assert p['truncated'] is True


def test_make_new_entity_proposal_journal_without_id():
    p = make_new_entity_proposal(name='X', suggested_type='character', draft_entry='d', reason='', journal={})
    assert p['_journal_id'] is None
    assert p['_source_journal_url'] is None
    assert p['source_journal'] is None


def test_make_error_proposal_carry_all_keys():
    journal = {'id': 9, 'name': 'Session 2'}
    p = make_error_proposal(
        entity_id='111',
        entity_kind='character',
        entity_local_id=5,
        entity_name='Alice',
        journal=journal,
        error='boom',
        previous_entry='Old text.',
    )
    assert p['proposal_type'] == PROPOSAL_TYPE_UPDATE
    assert p['entity_id'] == '111'
    assert p['entity_kind'] == 'character'
    assert p['entity_local_id'] == 5
    assert p['entity_name'] == 'Alice'
    assert p['source_journal'] == 'Session 2'
    assert p['_journal_id'] == 9
    assert p['_source_journal_url'] == 'https://app.kanka.io/campaigns/42/journal/9'
    assert p['previous_entry'] == 'Old text.'
    assert p['previous_entry_full'] == 'Old text.'
    assert p['proposed_entry'] == ''
    assert p['change_summary'] == ''
    assert p['relation_changes'] == []
    assert p['uncertain'] == []
    assert p['truncated'] is False
    assert p['_llm_error'] == 'boom'
    assert p['status'] == PROPOSAL_STATUS_PENDING


def test_make_error_proposal_default_previous_entry_empty():
    p = make_error_proposal(
        entity_id='1', entity_kind='character', entity_local_id=1, entity_name='A', journal={}, error='e'
    )
    assert p['previous_entry'] == ''
    assert p['previous_entry_full'] == ''
    assert p['_source_journal_url'] is None


# ---------------------------------------------------------------------------
# Stub detection
# ---------------------------------------------------------------------------


def test_is_llm_error_stub_pure_stub():
    assert is_llm_error_stub({'_llm_error': 'boom'}) is True


def test_is_llm_error_stub_full_error_proposal_is_not_stub():
    # The ingest fallback queues a FULL proposal carrying both keys — the
    # ingest dispatch checks proposal_type first, so stub detection must
    # exclude it.
    full = make_error_proposal(
        entity_id='1', entity_kind='character', entity_local_id=1, entity_name='A', journal={}, error='boom'
    )
    assert is_llm_error_stub(full) is False


def test_is_llm_error_stub_normal_proposal():
    assert is_llm_error_stub({'proposal_type': PROPOSAL_TYPE_UPDATE, 'proposed_entry': 'text'}) is False


def test_is_llm_error_stub_non_dict():
    assert is_llm_error_stub(None) is False
    assert is_llm_error_stub('error') is False
    assert is_llm_error_stub(['_llm_error']) is False


# ---------------------------------------------------------------------------
# validate_proposal
# ---------------------------------------------------------------------------


def _valid_update():
    return {
        'proposal_type': PROPOSAL_TYPE_UPDATE,
        'entity_id': '1',
        'entity_local_id': 1,
        'entity_name': 'Alice',
        'proposed_entry': 'New synopsis.',
    }


def _valid_new_entity():
    return {
        'proposal_type': PROPOSAL_TYPE_NEW_ENTITY,
        'entity_name': 'New Guild',
        'suggested_type': 'organization',
        'draft_entry': 'A guild.',
    }


def test_validate_valid_proposals_pass():
    assert validate_proposal(_valid_update()) == []
    assert validate_proposal(_valid_new_entity()) == []


@pytest.mark.parametrize('missing', ['entity_id', 'entity_local_id', 'proposed_entry'])
def test_validate_update_rejects_missing_keys(missing):
    p = _valid_update()
    del p[missing]
    errors = validate_proposal(p)
    assert len(errors) == 1
    assert missing in errors[0]


@pytest.mark.parametrize('missing', ['entity_name', 'suggested_type', 'draft_entry'])
def test_validate_new_entity_rejects_missing_keys(missing):
    p = _valid_new_entity()
    del p[missing]
    errors = validate_proposal(p)
    assert len(errors) == 1
    assert missing in errors[0]


def test_validate_unknown_type_rejected():
    errors = validate_proposal({'proposal_type': 'rebuilt', 'entity_id': '1'})
    assert len(errors) == 1
    assert 'unknown proposal_type' in errors[0]


def test_validate_missing_type_rejected():
    errors = validate_proposal({'entity_id': '1'})
    assert len(errors) == 1
    assert 'unknown proposal_type' in errors[0]


def test_validate_non_dict_rejected():
    assert 'not a dict' in validate_proposal(None)[0]
    assert 'not a dict' in validate_proposal('proposal')[0]


def test_validate_update_with_empty_proposed_entry_passes_presence_check():
    # Presence-only semantics: the apply guard keeps the separate
    # "synopsis was never generated" check — validate must not duplicate it.
    p = _valid_update()
    p['proposed_entry'] = ''
    assert validate_proposal(p) == []


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


def test_apply_result_keys_match_contract():
    assert APPLY_RESULT_KEYS == ('created_local_id', 'created_kind', 'created_entity_id', 'relation_results')


def test_build_journal_url():
    assert build_journal_url(123) == 'https://app.kanka.io/campaigns/42/journal/123'


# ---------------------------------------------------------------------------
# Producer wiring — the schema constructors/helpers are on the real paths
# ---------------------------------------------------------------------------

from unittest import mock as umock  # noqa: E402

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


def test_process_journal_llm_error_queues_full_error_proposal(monkeypatch):
    """The ingest LLM-failure path queues a FULL error proposal built by
    ``make_error_proposal`` — not the bare stub."""
    from kanka_wiki_updater.core import state
    from kanka_wiki_updater.sync import ingest_journal as ij
    from kanka_wiki_updater.sync.sync_events import default_callbacks

    queued = []
    with (
        umock.patch.object(ij, 'find_mentioned_entities', return_value=[42]),
        umock.patch.object(ij, 'propose_new_entities', return_value=[]),
        umock.patch.object(ij, 'build_synopsis_proposal', return_value={'_llm_error': 'boom'}),
        umock.patch.object(state, 'append_to_queue', side_effect=lambda ps: queued.extend(ps)),
    ):
        ij._process_journal(JOURNAL, dict(INDEX), set(), default_callbacks(), umock.MagicMock())

    assert len(queued) == 1
    p = queued[0]
    assert p['proposal_type'] == PROPOSAL_TYPE_UPDATE
    assert p['_llm_error'] == 'boom'
    assert p['entity_name'] == 'Kael Ironfist'
    assert p['entity_kind'] == 'character'
    assert p['entity_local_id'] == 101
    assert p['previous_entry'] == '<p>Old.</p>'
    assert p['previous_entry_full'] == '<p>Old.</p>'
    assert p['proposed_entry'] == ''
    assert p['_journal_id'] == '7'
    assert p['_source_journal_url'] == 'https://app.kanka.io/campaigns/42/journal/7'
    assert p['status'] == PROPOSAL_STATUS_PENDING


def test_regenerate_skipped_entity_stub_branch_uses_stub_message():
    """A stub from the generator surfaces its ``_llm_error`` via
    ``is_llm_error_stub`` (error_kind='llm')."""
    from kanka_wiki_updater.sync import synopsis_generator as sg

    client = umock.MagicMock()
    client.get_journals.return_value = [JOURNAL]
    with (
        umock.patch.object(sg, 'build_entity_index', return_value=dict(INDEX)),
        umock.patch('kanka_wiki_updater.sync.ingest_journal.find_mentioned_entities', return_value=[42]),
        umock.patch('kanka_wiki_updater.sync.relation_types.RelationTypeTracker'),
        umock.patch.object(sg, 'build_synopsis_proposal', return_value={'_llm_error': 'boom'}),
    ):
        result = sg.regenerate_skipped_entity(client, journal_name='Session 7', entity_name='Kael Ironfist')

    assert result['error'] == 'boom'
    assert result['error_kind'] == 'llm'
    assert result.get('status') != 'queued'


def test_regenerate_update_stub_branch_returns_structured_error():
    """``_regenerate_update`` detects the stub via ``is_llm_error_stub``."""
    from kanka_wiki_updater.sync import synopsis_generator as sg

    client = umock.MagicMock()
    client.fetch_by_kind.return_value = [{'id': 101, 'entity_id': '42', 'entry': '<p>Old.</p>'}]
    proposal = {
        'proposal_type': PROPOSAL_TYPE_UPDATE,
        'entity_id': '42',
        'entity_kind': 'character',
        'entity_local_id': 101,
        'entity_name': 'Kael Ironfist',
    }
    with (
        umock.patch.object(sg, 'build_entity_index', return_value={}),
        umock.patch.object(sg, 'build_synopsis_proposal', return_value={'_llm_error': 'boom'}),
    ):
        out = sg._regenerate_update(client, proposal, JOURNAL, 100)

    assert out == {'ok': False, 'error': 'LLM call failed: boom'}


def test_routes_review_carries_apply_result_keys_via_constant():
    """The web carry-over loop uses APPLY_RESULT_KEYS — no hand-copied tuple."""
    import inspect

    from kanka_wiki_updater.review.web import routes_review

    src = inspect.getsource(routes_review)
    assert 'APPLY_RESULT_KEYS' in src
    assert "('created_local_id', 'created_kind', 'created_entity_id', 'relation_results')" not in src


def test_queue_roundtrip_preserves_internal_keys(state_db):
    """append_to_queue → load_queue keeps underscore keys and enrichment
    fields intact (SQLite JSON round-trip is lossless for the schema)."""
    from kanka_wiki_updater.core import state

    proposal = make_error_proposal(
        entity_id='42',
        entity_kind='character',
        entity_local_id=101,
        entity_name='Alice',
        journal={'id': '7', 'name': 'Session 7'},
        error='boom',
        previous_entry='Old.',
    )
    proposal['relation_changes'] = [
        {'action': 'create', 'relation': 'ally', 'target_name': 'Bob', '_type_status': 'known', 'similar_types': []},
    ]
    state.append_to_queue([proposal])

    data = state.load_queue()
    p = data['proposals'][0]
    assert p['_journal_id'] == '7'
    assert p['_source_journal_url'] == 'https://app.kanka.io/campaigns/42/journal/7'
    assert p['_llm_error'] == 'boom'
    assert p['previous_entry_full'] == 'Old.'
    assert p['relation_changes'][0]['_type_status'] == 'known'
    assert p['proposal_id']  # stable ID backfilled by load_queue
