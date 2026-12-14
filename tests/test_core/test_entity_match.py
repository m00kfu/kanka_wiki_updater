"""Unit tests for core.entity_match — shared name resolution + relation accessors."""

from types import SimpleNamespace

from kanka_wiki_updater.core.entity_match import (
    build_entity_index,
    build_name_map,
    exact_entity_match,
    get_or_build_index,
    rel_fields,
    rel_id,
    rel_owner,
    rel_target,
    resolve_entity_name,
    to_dict,
)


def _row(eid, local_id, name, entry='', relations=None):
    return {
        'entity_id': eid,
        'id': local_id,
        'name': name,
        'entry': entry,
        'relations': relations or [],
    }


def _index_rows(*rows):
    """Build an index dict directly from row dicts (bypasses the client)."""
    index = {}
    for row in rows:
        index[row['entity_id']] = {
            'kind': 'character',
            'local_id': row['id'],
            'entity_id': row['entity_id'],
            'name': row['name'],
            'entry': row.get('entry', ''),
            'relations': row.get('relations', []),
        }
    return index


def _cache(*rows):
    """(index, name_map) tuple cache as produced by get_or_build_index."""
    index = _index_rows(*rows)
    return index, build_name_map(index)


class FakeClient:
    """Minimal stand-in for KankaClient with all four kind endpoints."""

    def __init__(self, characters=None, locations=None, organizations=None, creatures=None):
        self._data = {
            'characters': characters or [],
            'locations': locations or [],
            'organizations': organizations or [],
            'creatures': creatures or [],
        }

    def get_characters(self):
        return self._data['characters']

    def get_locations(self):
        return self._data['locations']

    def get_organizations(self):
        return self._data['organizations']

    def get_creatures(self):
        return self._data['creatures']


# ── relation accessors ────────────────────────────────────────────────


def test_rel_target_from_dict():
    assert rel_target({'target_id': 456}) == 456
    assert rel_target({}) is None


def test_rel_target_from_object():
    class Rel:
        target_id = 789

    assert rel_target(Rel()) == 789


def test_rel_owner_from_dict():
    assert rel_owner({'owner_id': 111}) == 111
    assert rel_owner({}) is None


def test_rel_owner_from_object():
    class Rel:
        owner_id = 222

    assert rel_owner(Rel()) == 222


def test_rel_id_from_dict():
    assert rel_id({'id': 333}) == 333
    assert rel_id({}) is None


def test_rel_id_from_object():
    class Rel:
        id = 444

    assert rel_id(Rel()) == 444


def test_rel_fields_from_dict():
    rel = {'relation': 'Ally', 'attitude': 30}
    assert rel_fields(rel) == {'relation': 'Ally', 'attitude': 30}
    assert rel_fields({'relation': 'Foe'}) == {'relation': 'Foe', 'attitude': None}


def test_rel_fields_from_object():
    class Rel:
        relation = 'Enemy'
        attitude = -50

    assert rel_fields(Rel()) == {'relation': 'Enemy', 'attitude': -50}


def test_rel_fields_none():
    assert rel_fields(None) is None


# ── to_dict ───────────────────────────────────────────────────────────


def test_to_dict_passthrough():
    d = {'a': 1}
    assert to_dict(d) is d


def test_to_dict_simple_namespace():
    obj = SimpleNamespace(entity_id=7, name='Wigluf')
    assert to_dict(obj) == {'entity_id': 7, 'name': 'Wigluf'}


def test_to_dict_unsupported_object_returned_as_is():
    # vars(5) raises TypeError — the fallback returns the object unchanged.
    assert to_dict(5) == 5


# ── build_name_map ────────────────────────────────────────────────────


def test_build_name_map_strips_and_lowercases():
    index = _index_rows(_row(1, 10, '  Alice  '), _row(2, 20, 'BOB'))
    assert build_name_map(index) == {'alice': 1, 'bob': 2}


def test_build_name_map_skips_nameless_rows():
    index = {1: {'kind': 'character', 'name': 'Alice'}, 2: {'kind': 'character'}}
    assert build_name_map(index) == {'alice': 1}


# ── build_entity_index ────────────────────────────────────────────────


def test_build_entity_index_all_kinds():
    client = FakeClient(
        characters=[_row(1, 10, 'Alice')],
        locations=[_row(2, 20, 'Neverwinter')],
        organizations=[_row(3, 30, 'Xanathar Guild')],
        creatures=[_row(4, 40, 'Displacer Beast')],
    )
    index = build_entity_index(client)
    assert set(index) == {1, 2, 3, 4}
    assert index[1]['kind'] == 'character'
    assert index[2]['kind'] == 'location'
    assert index[3]['kind'] == 'organization'
    assert index[4]['kind'] == 'creature'
    # Superset row shape carries both ids.
    assert index[3]['local_id'] == 30
    assert index[3]['entity_id'] == 3


def test_build_entity_index_missing_optional_fields():
    client = FakeClient(characters=[{'entity_id': 1, 'id': 10, 'name': 'Alice'}])
    row = build_entity_index(client)[1]
    assert row['entry'] == ''
    assert row['relations'] == []


def test_build_entity_index_unknown_name_fallback():
    client = FakeClient(characters=[{'entity_id': 1, 'id': 10, 'name': None}])
    assert build_entity_index(client)[1]['name'] == '<UNKNOWN>'


def test_build_entity_index_per_kind_error_continues():
    class BrokenOrgClient(FakeClient):
        def get_organizations(self):
            raise RuntimeError('boom')

    client = BrokenOrgClient(characters=[_row(1, 10, 'Alice')], creatures=[_row(4, 40, 'Rust Monster')])
    index = build_entity_index(client)
    assert set(index) == {1, 4}


def test_build_entity_index_simple_namespace_rows():
    client = FakeClient(
        characters=[SimpleNamespace(entity_id=1, id=10, name='Alice', entry=None, relations=None)],
    )
    row = build_entity_index(client)[1]
    assert row['name'] == 'Alice'
    assert row['entry'] == ''
    assert row['relations'] == []


# ── get_or_build_index ────────────────────────────────────────────────


def test_get_or_build_index_dict_builds_fresh():
    client = FakeClient(characters=[_row(1, 10, 'Alice')])
    index, name_map = get_or_build_index(client, {})
    assert set(index) == {1}
    assert name_map == {'alice': 1}


def test_get_or_build_index_tuple_passthrough():
    cache = _cache(_row(1, 10, 'Alice'))
    index, name_map = get_or_build_index(None, cache)  # client never touched
    assert index is cache[0]
    assert name_map is cache[1]


# ── exact_entity_match ────────────────────────────────────────────────


def test_exact_match_case_insensitive():
    index = _index_rows(_row(1, 10, 'Alice'), _row(2, 20, 'Bob'))
    assert exact_entity_match('Alice', index) == 1
    assert exact_entity_match('bob', index) == 2


def test_exact_match_no_match():
    index = _index_rows(_row(1, 10, 'Alice'), _row(2, 20, 'Bob'))
    assert exact_entity_match('Charlie', index) is None


def test_exact_match_empty_and_whitespace_names():
    index = _index_rows(_row(1, 10, 'Alice'))
    assert exact_entity_match('', index) is None
    assert exact_entity_match('   ', index) is None
    assert exact_entity_match(None, index) is None


def test_exact_match_whitespace_in_entity_name():
    index = {1: {'name': '  Alice  '}}
    assert exact_entity_match('Alice', index) == 1


def test_exact_match_row_missing_name_skipped():
    index = {1: {'kind': 'character'}, 2: {'name': 'Alice'}}
    assert exact_entity_match('Alice', index) == 2


def test_exact_match_is_strict_no_substring_or_fuzzy():
    index = _index_rows(_row(1, 10, 'The Dark Castle'))
    assert exact_entity_match('dark castle', index) is None  # substring — rejected
    assert exact_entity_match('allice', index) is None  # fuzzy — rejected


# ── resolve_entity_name: wiki links ──────────────────────────────────


def test_wiki_link_resolves_known_id():
    cache = _cache(_row(9419438, 1, 'Zhentarim'))
    assert resolve_entity_name(None, '[organisation:9419438|Zhentarim]', cache) == 9419438


def test_wiki_link_unknown_id_falls_through_to_none():
    cache = _cache(_row(1, 10, 'Alice'))
    assert resolve_entity_name(None, '[character:999|Ghost]', cache) is None


def test_wiki_link_unknown_id_falls_through_with_raw_name():
    # Moved logic keeps the raw link string for the later tiers — the display
    # name is NOT extracted (same behaviour as the old sync_engine.resolve_entity).
    cache = _cache(_row(1, 10, 'Alice'))
    assert resolve_entity_name(None, '[character:999|Alice]', cache) is None


# ── resolve_entity_name: exact / substring / fuzzy tiers ─────────────


def test_exact_match_beats_fuzzy():
    cache = _cache(_row(1, 10, 'Alice'))
    assert resolve_entity_name(None, 'Alice', cache) == 1


def test_substring_unique_candidate():
    cache = _cache(_row(1, 10, 'The Dark Castle'), _row(2, 20, 'Neverwinter'))
    assert resolve_entity_name(None, 'dark castle', cache) == 1


def test_substring_requires_word_boundaries():
    cache = _cache(_row(1, 10, 'The Dark Castle'), _row(2, 20, 'Mydark Castle of Doom'))
    # 'dark' inside 'Mydark...' fails the boundary check; only entity 1 remains.
    assert resolve_entity_name(None, 'dark castle', cache) == 1


def test_substring_multi_word_order_matters():
    cache = _cache(_row(1, 10, 'The Dark Castle'))
    assert resolve_entity_name(None, 'castle dark', cache) is None


def test_short_needle_skips_substring_tier():
    cache = _cache(_row(1, 10, 'The Bears Den'))
    # 'bear' (4 chars) is a substring but below the 5-char guard; fuzzy is too weak.
    assert resolve_entity_name(None, 'bear', cache) is None


def test_fuzzy_match_above_cutoff():
    cache = _cache(_row(1, 10, 'Alice'))
    # SequenceMatcher('allice', 'alice') ≈ 0.91 ≥ 0.8 cutoff.
    assert resolve_entity_name(None, 'allice', cache) == 1


def test_no_match_returns_none():
    cache = _cache(_row(1, 10, 'Alice'))
    assert resolve_entity_name(None, 'zzzzzz', cache) is None


# ── resolve_entity_name: cache contract ──────────────────────────────


def test_empty_dict_cache_triggers_fresh_build():
    client = FakeClient(characters=[_row(1, 10, 'Alice')])
    assert resolve_entity_name(client, 'Alice', {}) == 1


def test_fresh_build_covers_all_kinds():
    # Organizations/creatures are resolvable by name now (were invisible before).
    client = FakeClient(organizations=[_row(3, 30, 'Xanathar Guild')], creatures=[_row(4, 40, 'Owlbear')])
    assert resolve_entity_name(client, 'Xanathar Guild', {}) == 3
    assert resolve_entity_name(client, 'Owlbear', {}) == 4
