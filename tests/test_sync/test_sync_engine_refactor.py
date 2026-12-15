"""Tests for the M1 refactor of apply_proposal — structured phase results.

Covers the behaviour the refactor made explicit but must not change:
- a synopsis-phase failure (e.g. HTTP error) does NOT abort relation
  processing — both the failure and the successful relation details are
  reported in the result (visibility-only contract),
- the failure result carries a structured ``details`` list (the old code
  discarded details exactly when things went wrong),
- ``_relation_write_action`` upsert predicate semantics,
- ``_resolve_relation_entity_id`` replaces the old ``'entity_id' in locals()``
  check with an explicit ``(entity_id, error)`` pair,
- the relation-change decomposition helpers: ``_has_reverse_same_type``
  truth table, unknown-action dispatch, and ``_make_relation_result`` shape.
"""

from unittest.mock import MagicMock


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


class TestSynopsisFailureDoesNotBlockRelations:
    def test_synopsis_http_error_still_applies_relations(self):
        """update_entity_entry raises → relations still apply; both reported."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.update_entity_entry.side_effect = RuntimeError('HTTP 500 boom')
        client.create_relation.return_value = {'data': {'id': 9}}
        proposal = update_proposal(
            relation_changes=[
                {'action': 'create', 'relation': 'Friend of', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        # Relation still applied despite the synopsis failure (visibility-only).
        client.create_relation.assert_called_once_with(101, 102, 'Friend of', 50)
        assert result['ok'] is False
        assert 'HTTP 500 boom' in result['message']
        # ...and the success is visible alongside the failure.
        assert result['details'] == ["Created relation -> Bob: 'Friend of'"]

    def test_failure_result_includes_details_key_with_context(self):
        """A failed relation apply still surfaces skip/noop context via details."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_relation.side_effect = RuntimeError('HTTP 409')
        proposal = update_proposal(
            relation_changes=[
                # Unresolvable target → skipped (warning), then a failing create.
                {'action': 'create', 'relation': 'ally', 'target_name': 'Ghost', 'attitude': None},
                {'action': 'create', 'relation': 'Friend of', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'Failed to create relation' in result['message']
        assert result['warnings'] == ['Skipped create relation -> Ghost: entity not found in Kanka.']
        # details key exists on failure and is a list (additive contract).
        assert isinstance(result['details'], list)

    def test_success_result_carries_details(self):
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_relation.return_value = {'data': {'id': 9}}
        proposal = update_proposal(
            relation_changes=[
                {'action': 'create', 'relation': 'Friend of', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is True
        assert "Updated synopsis for 'Alice'" in result['details']
        assert "Created relation -> Bob: 'Friend of'" in result['details']


class TestRelationWriteActionPredicate:
    def test_create_action_always_creates(self):
        from kanka_wiki_updater.sync.sync_engine import _relation_write_action

        assert _relation_write_action('create', None) == 'create'
        # An explicit create stays a create even when a relation exists
        # (the API call then fails with a duplicate error — original semantics).
        assert _relation_write_action('create', {'id': 5}) == 'create'

    def test_update_action_upserts(self):
        from kanka_wiki_updater.sync.sync_engine import _relation_write_action

        # update on a missing relation creates it.
        assert _relation_write_action('update', None) == 'create'
        assert _relation_write_action('update', {'id': 5}) == 'update'


class TestResolveRelationEntityId:
    def test_update_uses_proposal_entity_id(self):
        from kanka_wiki_updater.sync.sync_engine import _resolve_relation_entity_id

        client = make_client()
        proposal = update_proposal(entity_id='101')
        eid, error = _resolve_relation_entity_id(client, proposal, lambda name: None)
        assert eid == 101
        assert error is None

    def test_update_falls_back_to_name_resolution(self):
        from kanka_wiki_updater.sync.sync_engine import _resolve_relation_entity_id

        client = make_client()
        proposal = update_proposal(entity_id=None)
        eid, error = _resolve_relation_entity_id(client, proposal, lambda name: 101 if name == 'Alice' else None)
        assert eid == 101
        assert error is None

    def test_update_unresolvable_returns_error_not_exception(self):
        from kanka_wiki_updater.sync.sync_engine import _resolve_relation_entity_id

        client = make_client()
        proposal = update_proposal(entity_id=None)
        eid, error = _resolve_relation_entity_id(client, proposal, lambda name: None)
        assert eid is None
        assert "Cannot find entity_id for 'Alice'" in error

    def test_new_entity_without_created_id_returns_error(self):
        from kanka_wiki_updater.sync.sync_engine import _resolve_relation_entity_id

        client = make_client()
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'Newcomer',
            'relation_changes': [],
        }
        eid, error = _resolve_relation_entity_id(client, proposal, lambda name: None)
        assert eid is None
        assert 'Cannot resolve relations for new entity' in error

    def test_new_entity_uses_created_entity_id(self):
        from kanka_wiki_updater.sync.sync_engine import _resolve_relation_entity_id

        client = make_client()
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'Newcomer',
            'created_entity_id': 202,
            'relation_changes': [],
        }
        eid, error = _resolve_relation_entity_id(client, proposal, lambda name: None)
        assert eid == 202
        assert error is None


class TestBlockedSynopsisPhase:
    def test_blocked_status_skips_relations_without_extra_error(self):
        """created_local_id without entity_id → single actionable error, no
        misleading 'Cannot resolve relations for new entity' stacked on top."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        proposal = {
            'proposal_type': 'new_entity',
            'entity_name': 'Newcomer',
            'suggested_type': 'character',
            'draft_entry': '',
            'created_local_id': 55,
            'created_kind': 'character',
            'created_entity_id': None,
            'relation_changes': [
                {'action': 'create', 'target_name': 'Alice', 'relation': 'knows', 'attitude': None},
            ],
        }

        result = apply_proposal(client, proposal, {})

        assert result['ok'] is False
        assert 'could not be read' in result['message']
        assert 'Cannot resolve relations' not in result['message']
        client.create_relation.assert_not_called()


class TestReverseSameTypeRelationGuard:
    """Audit item 3: a same-type relation in the opposite direction must not
    fall through to create_relation (Kanka rejects with 409)."""

    def _reverse_rel(self):
        # Bob (102) 'commands' Alice (101) — reverse of the proposed
        # Alice 'commands' Bob.
        return {'id': 77, 'owner_id': 102, 'target_id': 101, 'relation': 'Commands', 'attitude': 50}

    def test_create_skipped_with_noop_when_reverse_same_type_exists(self):
        """Explicit assertions: noop status, note present, nothing recorded."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client(existing_relations=[self._reverse_rel()])
        client.create_relation.return_value = {'data': {'id': 9}}
        proposal = update_proposal(
            relation_changes=[
                {'action': 'create', 'relation': 'commands', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        client.create_relation.assert_not_called()
        # noop → informational, not a warning/error; message + note in details.
        assert result['ok'] is True
        assert any('opposite direction' in d for d in result['details'])
        assert 'relation_results' not in proposal

    def test_update_still_applies_when_reverse_same_type_exists(self):
        """A forward relation exists alongside the reverse duplicate → the
        update path is legitimate and must still run."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        forward = {'id': 88, 'owner_id': 101, 'target_id': 102, 'relation': 'Commands', 'attitude': 50}
        client = make_client(existing_relations=[self._reverse_rel(), forward])
        client.update_relation.return_value = {'data': {'id': 88}}
        proposal = update_proposal(
            relation_changes=[
                {'action': 'update', 'relation': 'commands', 'target_name': 'Bob', 'attitude': 60},
            ]
        )

        result = apply_proposal(client, proposal, {})

        client.update_relation.assert_called_once()
        assert result['ok'] is True
        assert 'Updated relation' in result['message']


class TestHasReverseSameType:
    """Truth table for the reverse-direction same-type guard predicate."""

    @staticmethod
    def _rel(owner, target, relation):
        return {'id': 1, 'owner_id': owner, 'target_id': target, 'relation': relation}

    def test_reverse_same_type_detected(self):
        from kanka_wiki_updater.sync.sync_engine import _has_reverse_same_type

        # Proposing Alice→Bob 'commands' while Bob→Alice 'commands' exists.
        rels = [self._rel(102, 101, 'Commands')]
        assert _has_reverse_same_type(rels, 102, 101, 'commands') is True

    def test_forward_relation_is_not_reverse(self):
        from kanka_wiki_updater.sync.sync_engine import _has_reverse_same_type

        rels = [self._rel(101, 102, 'Commands')]
        assert _has_reverse_same_type(rels, 102, 101, 'commands') is False

    def test_different_type_does_not_match(self):
        from kanka_wiki_updater.sync.sync_engine import _has_reverse_same_type

        rels = [self._rel(102, 101, 'Ally of')]
        assert _has_reverse_same_type(rels, 102, 101, 'commands') is False

    def test_match_is_case_and_whitespace_insensitive(self):
        from kanka_wiki_updater.sync.sync_engine import _has_reverse_same_type

        # Callers normalise the proposed label (strip+lower) before calling;
        # the stored label's case/padding must not matter.
        rels = [self._rel(102, 101, '  COMMANDS ')]
        assert _has_reverse_same_type(rels, 102, 101, 'commands') is True

    def test_empty_list_returns_false(self):
        from kanka_wiki_updater.sync.sync_engine import _has_reverse_same_type

        assert _has_reverse_same_type([], 102, 101, 'commands') is False

    def test_non_dict_relation_supported(self):
        from kanka_wiki_updater.sync.sync_engine import _has_reverse_same_type

        class Rel:
            owner_id = 102
            target_id = 101
            relation = 'Commands'

        assert _has_reverse_same_type([Rel()], 102, 101, 'commands') is True


class TestUnknownActionDispatch:
    def test_unknown_action_is_skipped_with_explanatory_message(self):
        """An action outside delete/create/update must surface as a skipped
        warning, not silently disappear or hit the API."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = make_client()
        client.create_relation.return_value = {'data': {'id': 9}}
        proposal = update_proposal(
            relation_changes=[
                {'action': 'rename', 'relation': 'ally', 'target_name': 'Bob', 'attitude': 50},
            ]
        )

        result = apply_proposal(client, proposal, {})

        client.create_relation.assert_not_called()
        client.update_relation.assert_not_called()
        client.delete_relation.assert_not_called()
        assert result['ok'] is True  # skipped → warning, not error
        assert len(result['warnings']) == 1
        assert 'unknown action' in result['warnings'][0]
        assert 'rename' in result['warnings'][0]


class TestRelationResultShape:
    EXPECTED_KEYS = frozenset(
        {
            'action_taken',
            'target_id',
            'target_name',
            'owner_id',
            'previous',
            'status',
            'message',
            'notes',
        }
    )

    def test_factory_returns_exact_keys_with_defaults(self):
        from kanka_wiki_updater.sync.sync_engine import _make_relation_result

        result = _make_relation_result('Bob', 101)

        assert set(result) == self.EXPECTED_KEYS
        assert result['action_taken'] is None
        assert result['target_id'] is None
        assert result['target_name'] == 'Bob'
        assert result['owner_id'] == 101
        assert result['previous'] is None
        assert result['status'] == 'noop'
        assert result['message'] is None
        assert result['notes'] == []

    def test_notes_list_is_not_shared_between_calls(self):
        from kanka_wiki_updater.sync.sync_engine import _make_relation_result

        a = _make_relation_result('Bob', 101)
        b = _make_relation_result('Bob', 101)
        a['notes'].append('x')
        assert b['notes'] == []
