"""Direct unit tests for the extracted build_synopsis_proposal pipeline steps.

These exercise the named helper functions *without* mocking ``chat_json`` —
the whole point of the M10 extraction is that each step is testable in
isolation:

* ``_annotate_type_status``     — relation-label validation annotation
* ``_detect_info_loss``         — previous-text comparison + truncation heuristic
* ``_apply_attitude_deltas``    — attitude_delta → absolute attitude conversion
* ``_validate_relation_changes``— full relations sub-pipeline (annotate →
  attitudes → reciprocals → re-annotate)
* ``_split_journal_tag``        — journal-tag splitting shared by dedup +
  italics injection (M11)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kanka_wiki_updater.sync.relation_types import RelationTypeTracker
from kanka_wiki_updater.sync.synopsis_generator import (
    _annotate_type_status,
    _apply_attitude_deltas,
    _detect_info_loss,
    _split_journal_tag,
    _validate_relation_changes,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tracker(*labels):
    """In-memory tracker (add_type never touches the DB until save())."""
    tracker = RelationTypeTracker()
    for label in labels:
        tracker.add_type(label)
    return tracker


def _entity(name='Alice', entry='', relations=None):
    return {'name': name, 'kind': 'character', 'entry': entry, 'local_id': 1, 'relations': relations or []}


# ---------------------------------------------------------------------------
# _annotate_type_status
# ---------------------------------------------------------------------------


def test_annotate_known_label():
    tracker = _tracker('ally')
    out = _annotate_type_status({'relation': 'Ally', 'action': 'create'}, tracker)
    assert out['_type_status'] == 'known'
    assert out['similar_types'] == []


def test_annotate_unknown_label_gets_suggestions():
    tracker = _tracker('ally')
    out = _annotate_type_status({'relation': 'allyy'}, tracker)  # near-miss of 'ally'
    assert out['_type_status'] == 'new_suggested'
    assert 'ally' in out['similar_types']


def test_annotate_empty_label_is_known():
    tracker = _tracker('ally')
    out = _annotate_type_status({'relation': '  '}, tracker)
    assert out['_type_status'] == 'known'
    assert out['similar_types'] == []


def test_annotate_missing_label_is_known():
    tracker = _tracker('ally')
    out = _annotate_type_status({'action': 'create'}, tracker)
    assert out['_type_status'] == 'known'


def test_annotate_no_tracker_is_unknown():
    out = _annotate_type_status({'relation': 'Ally'}, None)
    assert out['_type_status'] == 'unknown'
    assert out['similar_types'] == []


def test_annotate_pre_annotated_passes_through():
    """setdefault semantics: entries that already carry _type_status are untouched."""
    tracker = _tracker('ally')
    rc = {'relation': 'whatever', '_type_status': 'new_suggested', 'similar_types': ['x']}
    out = _annotate_type_status(rc, tracker)
    assert out['_type_status'] == 'new_suggested'
    assert out['similar_types'] == ['x']


def test_annotate_returns_copy():
    tracker = _tracker('ally')
    rc = {'relation': 'Ally'}
    out = _annotate_type_status(rc, tracker)
    assert out is not rc
    assert '_type_status' not in rc  # original untouched


# ---------------------------------------------------------------------------
# _detect_info_loss
# ---------------------------------------------------------------------------


def test_detect_info_loss_flags_short_output():
    entity = _entity(entry='word ' * 100)  # 500 chars
    proposed = 'short.'  # way below 65%
    previous_text, flagged = _detect_info_loss(proposed, entity)
    assert flagged is True
    assert previous_text == entity['entry']


def test_detect_info_loss_no_flag_for_similar_length():
    entity = _entity(entry='word ' * 100)
    proposed = 'word ' * 80  # 80% of original
    _, flagged = _detect_info_loss(proposed, entity)
    assert flagged is False


def test_detect_info_loss_strips_citation_tags_before_measuring():
    """Journal tags are stripped from the previous text so length comparisons
    aren't skewed by citation markup."""
    tag = '[journal:1|Session One]'
    body = 'word ' * 90  # 450 chars
    entity = _entity(entry=tag + body)
    proposed = body  # identical to stripped text → no flag despite tag overhead
    previous_text, flagged = _detect_info_loss(proposed, entity)
    assert previous_text == body  # tags stripped
    assert flagged is False


def test_detect_info_loss_strip_empty_falls_back_to_raw():
    """If the entry is ALL citation tags, stripping empties it — fall back to raw."""
    entity = _entity(entry='[journal:1|Session One]')
    proposed = 'x' * 100
    previous_text, _ = _detect_info_loss(proposed, entity)
    assert previous_text == entity['entry']


def test_detect_info_loss_threshold_boundary():
    entity = _entity(entry='a' * 100)
    # Exactly 65% → not flagged (strict <)
    _, flagged = _detect_info_loss('a' * 65, entity)
    assert flagged is False
    # One char below → flagged
    _, flagged = _detect_info_loss('a' * 64, entity)
    assert flagged is True


# ---------------------------------------------------------------------------
# _apply_attitude_deltas
# ---------------------------------------------------------------------------


def test_attitude_create_unresolvable_target_baseline_zero():
    """Delta on 'create' applies from baseline 0 even when target_name doesn't resolve."""
    rels = [{'action': 'create', 'target_name': 'Nowhere', 'relation': 'ally', 'attitude_delta': 15}]
    _apply_attitude_deltas(rels, _entity(), index={})
    assert rels[0]['attitude'] == 15
    assert 'attitude_delta' not in rels[0]  # transient field removed


def test_attitude_update_resolvable_target_uses_current_score():
    index = {999: {'name': 'Carol'}}
    entity = _entity(relations=[{'target_id': 999, 'relation': 'acquaintance', 'attitude': 20}])
    rels = [{'action': 'update', 'target_name': 'Carol', 'relation': 'rival', 'attitude_delta': -10}]
    _apply_attitude_deltas(rels, entity, index)
    assert rels[0]['attitude'] == 10


def test_attitude_clamped_to_100():
    index = {999: {'name': 'Carol'}}
    entity = _entity(relations=[{'target_id': 999, 'relation': 'ally', 'attitude': 95}])
    rels = [{'action': 'update', 'target_name': 'Carol', 'relation': 'ally', 'attitude_delta': 10}]
    _apply_attitude_deltas(rels, entity, index)
    assert rels[0]['attitude'] == 100


def test_attitude_delete_action_skipped():
    rels = [{'action': 'delete', 'target_name': 'Carol', 'relation': 'rival'}]
    _apply_attitude_deltas(rels, _entity(), index={999: {'name': 'Carol'}})
    assert 'attitude' not in rels[0]


def test_attitude_missing_delta_leaves_attitude_unset():
    """Backward compat: no attitude_delta → no attitude key (downstream leaves it as-is)."""
    rels = [{'action': 'create', 'target_name': 'Carol', 'relation': 'ally'}]
    _apply_attitude_deltas(rels, _entity(), index={999: {'name': 'Carol'}})
    assert 'attitude' not in rels[0]


# ---------------------------------------------------------------------------
# _validate_relation_changes (full sub-pipeline)
# ---------------------------------------------------------------------------


def test_validate_annotates_originals_and_generates_reciprocals():
    tracker = _tracker('ally', 'child')
    raw = [{'action': 'create', 'target_name': 'Bob', 'relation': 'ally', 'attitude_delta': 15}]
    out = _validate_relation_changes(raw, tracker, _entity(name='Alice'), index={})

    assert len(out) == 2  # original + reciprocal
    original, reciprocal = out
    # Original: annotated, attitude applied, delta consumed
    assert original['_type_status'] == 'known'
    assert original['attitude'] == 15
    assert 'attitude_delta' not in original
    # Reciprocal: mirrored, inherits attitude, annotated via its own lookup
    assert reciprocal['target_name'] == 'Alice'
    assert reciprocal['relation'] == 'ally'  # symmetric → same label
    assert reciprocal['attitude'] == 15
    assert reciprocal['_type_status'] == 'known'


def test_validate_reciprocal_of_asymmetric_type_uses_inverse_label():
    tracker = _tracker('parent', 'child')
    raw = [{'action': 'create', 'target_name': 'Bob', 'relation': 'Parent'}]
    out = _validate_relation_changes(raw, tracker, _entity(name='Alice'), index={})

    original, reciprocal = out
    assert original['relation'] == 'Parent'
    assert reciprocal['relation'] == 'child'  # inverse of parent
    assert reciprocal['target_name'] == 'Alice'
    assert reciprocal['_type_status'] == 'known'


def test_validate_no_double_annotation_of_originals():
    """Originals keep their first annotation; the reciprocal pass must not overwrite it."""
    tracker = _tracker('ally')
    raw = [{'action': 'create', 'target_name': 'Bob', 'relation': 'allyy'}]  # near-miss → new_suggested
    out = _validate_relation_changes(raw, tracker, _entity(name='Alice'), index={})

    original, reciprocal = out
    assert original['_type_status'] == 'new_suggested'
    assert original['similar_types']  # suggestions from the first pass preserved
    # Reciprocal got its own (possibly different) annotation
    assert '_type_status' in reciprocal


def test_validate_no_tracker_marks_originals_unknown_and_leaves_reciprocals_bare():
    raw = [{'action': 'create', 'target_name': 'Bob', 'relation': 'Ally'}]
    out = _validate_relation_changes(raw, None, _entity(name='Alice'), index={})

    original, reciprocal = out
    assert original['_type_status'] == 'unknown'
    assert '_type_status' not in reciprocal  # reciprocal pass is tracker-gated (original behavior)


def test_validate_empty_input():
    assert _validate_relation_changes([], _tracker('ally'), _entity(), index={}) == []


# ---------------------------------------------------------------------------
# _split_journal_tag
# ---------------------------------------------------------------------------


def _check_split(s, expected_tag, expected_id, expected_name):
    """Assert the split of *s* and the end_idx invariant (s[:end_idx] is the tag)."""
    parsed = _split_journal_tag(s)
    assert parsed is not None, f'expected a tag in {s!r}'
    journal_id, name, end_idx = parsed
    assert journal_id == expected_id
    assert name == expected_name
    assert s[:end_idx] == expected_tag
    return end_idx


def test_split_named_tag_with_trailing_text():
    s = '[journal:5|Session 5] rest of text'
    end_idx = _check_split(s, '[journal:5|Session 5]', '5', 'Session 5')
    assert s[end_idx:] == ' rest of text'


def test_split_named_tag_without_trailing_text():
    s = '[journal:42|The Beginning]'
    end_idx = _check_split(s, '[journal:42|The Beginning]', '42', 'The Beginning')
    assert s[end_idx:] == ''


def test_split_nested_brackets_in_name():
    tag = '[journal:7|Session [location:9|Waterdeep] recap]'
    s = tag + ' more text'
    end_idx = _check_split(s, tag, '7', 'Session [location:9|Waterdeep] recap')
    assert s[end_idx:] == ' more text'


def test_split_bare_tag():
    s = '[journal:5] rest'
    end_idx = _check_split(s, '[journal:5]', '5', None)
    assert s[end_idx:] == ' rest'


def test_split_bare_tag_exact():
    _check_split('[journal:5]', '[journal:5]', '5', None)


def test_split_name_whitespace_preserved_raw():
    # Callers strip the name themselves; the splitter returns it verbatim.
    _check_split('[journal:5|  Name  ] x', '[journal:5|  Name  ]', '5', '  Name  ')


def test_split_non_numeric_id_rejected():
    assert _split_journal_tag('[journal:abc|Name]') is None
    assert _split_journal_tag('[journal:5x|Name]') is None
    assert _split_journal_tag('[journal:abc]') is None


def test_split_unclosed_tag_rejected():
    assert _split_journal_tag('[journal:5|Name') is None
    assert _split_journal_tag('[journal:5') is None


def test_split_non_journal_prefix_rejected():
    assert _split_journal_tag('') is None
    assert _split_journal_tag('plain text') is None
    assert _split_journal_tag('[location:5|Waterdeep]') is None
    assert _split_journal_tag('[journal:') is None


def test_split_double_close_bracket_edge():
    # '[journal:5]]' — the tag is '[journal:5]' and the extra ']' is remainder.
    s = '[journal:5]]'
    end_idx = _check_split(s, '[journal:5]', '5', None)
    assert s[end_idx:] == ']'
