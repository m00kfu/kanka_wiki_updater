"""Contract tests for ``synopsis_generator.regenerate_skipped_entity`` (R-N4 Phase 2b).

The helper is state-free: it locates the source journal, resolves the entity
(mentioned-in-journal first, then strict wiki-wide exact match), and runs the
forced synopsis proposal, returning a structured result with an ``error_kind``
driving the caller's HTTP mapping.  Route-level persistence (entity-result
log + queue) is covered in
``tests/test_review/test_review_web.py::TestSyncEntityResults``.
"""

from unittest import mock as umock

JOURNAL = {'id': 5, 'name': 'Session 5', 'entry': 'Hulda was there.'}
INDEX = {1: {'name': 'Hulda', 'entry': 'old'}}
PROPOSAL = {'proposal_type': 'update', 'entity_name': 'Hulda'}


def _run(
    client=None,
    *,
    journal_name=None,
    journal_id=None,
    entity_name='Hulda',
    journals=None,
    index=None,
    mentioned=None,
    llm_result=None,
    index_raises=None,
):
    """Drive regenerate_skipped_entity with all external deps mocked."""
    from kanka_wiki_updater.sync import synopsis_generator as sg

    if client is None:
        client = umock.MagicMock()
    client.get_journals.return_value = journals if journals is not None else [JOURNAL]

    if index_raises is not None:
        index_kwargs = {'side_effect': index_raises}
    else:
        index_kwargs = {'return_value': dict(INDEX) if index is None else index}

    with (
        umock.patch.object(sg, 'build_entity_index', **index_kwargs),
        umock.patch(
            'kanka_wiki_updater.sync.ingest_journal.find_mentioned_entities',
            return_value=mentioned if mentioned is not None else [1],
        ),
        umock.patch('kanka_wiki_updater.sync.relation_types.RelationTypeTracker'),
        umock.patch.object(sg, 'build_synopsis_proposal', return_value=llm_result),
    ):
        result = sg.regenerate_skipped_entity(
            client, journal_name=journal_name, journal_id=journal_id, entity_name=entity_name
        )
    return result, client


def test_queued_returns_proposal():
    result, _ = _run(journal_name='Session 5', llm_result=dict(PROPOSAL))
    assert result['status'] == 'queued'
    assert result['error_kind'] is None
    assert result['proposal'] == PROPOSAL
    assert result['journal'] == 'Session 5'


def test_skipped_when_generator_returns_none():
    result, _ = _run(journal_name='Session 5', llm_result=None)
    assert result['status'] == 'skipped'
    assert result['proposal'] is None
    assert result['error_kind'] is None


def test_llm_error_maps_to_llm_kind():
    result, _ = _run(journal_name='Session 5', llm_result={'_llm_error': 'boom'})
    assert result['status'] == 'error'
    assert result['error_kind'] == 'llm'
    assert result['error'] == 'boom'


def test_journal_not_found():
    result, _ = _run(journal_name='Ghost', journals=[])
    assert result['status'] == 'error'
    assert result['error_kind'] == 'not_found'
    assert 'Journal not found' in result['error']


def test_get_journals_failure_maps_upstream():
    client = umock.MagicMock()
    client.get_journals.side_effect = RuntimeError('net down')
    result, _ = _run(client, journal_name='Session 5')
    assert result['error_kind'] == 'upstream'
    assert 'Cannot contact Kanka' in result['error']


def test_index_build_failure_maps_upstream():
    result, _ = _run(journal_name='Session 5', index_raises=RuntimeError('boom'))
    assert result['error_kind'] == 'upstream'
    assert 'Cannot build entity index' in result['error']


def test_entity_not_found():
    result, _ = _run(journal_name='Session 5', entity_name='Ghost', mentioned=[])
    assert result['error_kind'] == 'not_found'
    assert 'Ghost' in result['error']


def test_journal_id_lookup_skips_name_scan():
    client = umock.MagicMock()
    client.get_journal.return_value = JOURNAL
    result, _ = _run(client, journal_id=5, llm_result=dict(PROPOSAL))
    client.get_journal.assert_called_once_with(5)
    client.get_journals.assert_not_called()
    assert result['status'] == 'queued'


def test_fallback_exact_name_match_when_not_mentioned():
    """Entity not in the journal's mention list still resolves via the
    strict wiki-wide exact-name fallback."""
    result, _ = _run(journal_name='Session 5', entity_name='Hulda', mentioned=[], llm_result=dict(PROPOSAL))
    assert result['status'] == 'queued'
    assert result['proposal'] == PROPOSAL
