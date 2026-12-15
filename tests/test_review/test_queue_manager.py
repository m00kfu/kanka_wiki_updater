"""Unit tests for the dict-based queue_manager helpers (R-N1).

Proposals are mutated in place as dicts (addressed by ``proposal_id`` via
:func:`find_proposal`), never by positional index — negative indices used to
silently address the wrong proposal.
"""

from kanka_wiki_updater.review import queue_manager as qm


def _proposal(**overrides):
    base = {
        'proposal_id': 'abc123',
        'proposal_type': 'update',
        'entity_name': 'Alice',
        'proposed_entry': '<p>Old.</p>',
        'status': 'pending',
    }
    base.update(overrides)
    return base


class TestFindProposal:
    def test_found(self):
        queue = [_proposal(proposal_id='x'), _proposal(proposal_id='y')]
        found = qm.find_proposal(queue, 'y')
        assert found is queue[1]

    def test_missing_returns_none(self):
        assert qm.find_proposal([_proposal()], 'nope') is None

    def test_empty_queue_returns_none(self):
        assert qm.find_proposal([], 'x') is None

    def test_legacy_proposal_without_id_never_matches(self):
        assert qm.find_proposal([{'entity_name': 'Alice'}], 'x') is None


class TestEditProposalText:
    def test_update_sets_proposed_entry(self):
        p = _proposal()
        qm.edit_proposal_text(p, '<p>New.</p>')
        assert p['proposed_entry'] == '<p>New.</p>'

    def test_new_entity_sets_draft_entry(self):
        p = _proposal(proposal_type='new_entity', draft_entry='')
        p.pop('proposed_entry')
        qm.edit_proposal_text(p, '<p>Draft.</p>')
        assert p['draft_entry'] == '<p>Draft.</p>'
        assert 'proposed_entry' not in p


class TestUpdateStatus:
    def test_approved_all_maps_to_applied(self):
        p = _proposal()
        assert qm.update_status(p, 'approved_all') == 'applied'
        assert p['status'] == 'applied'

    def test_approved_synopsis_only_maps_to_applied(self):
        p = _proposal()
        assert qm.update_status(p, 'approved_synopsis_only') == 'applied'
        assert p['status'] == 'applied'

    def test_rejected(self):
        p = _proposal()
        assert qm.update_status(p, 'rejected') == 'rejected'
        assert p['status'] == 'rejected'

    def test_invalid_value_returns_none_and_leaves_status(self):
        p = _proposal()
        assert qm.update_status(p, 'banana') is None
        assert p['status'] == 'pending'


class TestRelationChanges:
    def test_add_creates_list_and_appends(self):
        p = _proposal()
        entry = qm.add_relation_change(p, 'create', 'Bob', relation='ally', attitude='warm')
        assert p['relation_changes'] == [entry]
        assert entry == {
            'action': 'create',
            'target_name': 'Bob',
            'relation': 'ally',
            'attitude': 'warm',
            'reason': '',
            'owner_name': '',
        }

    def test_add_appends_to_existing_list(self):
        p = _proposal(relation_changes=[{'target_name': 'Bob'}])
        qm.add_relation_change(p, 'update', 'Carol')
        assert [rc['target_name'] for rc in p['relation_changes']] == ['Bob', 'Carol']

    def test_delete_removes_by_target_name(self):
        p = _proposal(relation_changes=[{'target_name': 'Bob'}, {'target_name': 'Carol'}])
        assert qm.delete_relation_change(p, 'Bob') is True
        assert [rc['target_name'] for rc in p['relation_changes']] == ['Carol']

    def test_delete_missing_returns_false(self):
        p = _proposal(relation_changes=[])
        assert qm.delete_relation_change(p, 'Nobody') is False

    def test_delete_on_proposal_without_list_returns_false(self):
        assert qm.delete_relation_change(_proposal(), 'Bob') is False

    def test_update_fields(self):
        p = _proposal(relation_changes=[{'target_name': 'Bob', 'relation': 'ally'}])
        rc = qm.update_relation_change(p, 'Bob', relation='enemy', attitude='wrath')
        assert rc['relation'] == 'enemy'
        assert rc['attitude'] == 'wrath'
        # Mutated in place on the proposal.
        assert p['relation_changes'][0] is rc

    def test_update_missing_returns_none(self):
        p = _proposal(relation_changes=[])
        assert qm.update_relation_change(p, 'Nobody') is None
