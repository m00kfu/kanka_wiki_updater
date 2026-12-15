"""Tests for the shared entity-index cache used by batch approval.

Covers the speed-up plan (docs/plans/2026-12-13-speed-up-batch-approve.md):
- the entity index is built once and shared across proposals in a batch
  (instead of one paginated rebuild per proposal),
- entities created during review are inserted into the shared cache so later
  proposals resolve them as relation targets,
- ``apply_proposal`` memoizes ``get_relations`` per owner and invalidates the
  memo after any mutation.
"""

from unittest import mock

# ── Shared entity-index cache (web layer) ──────────────────────────────────


class TestSharedEntityIndexCache:
    def test_index_built_once_across_two_approvals(self, app_with_queue):
        """Two approvals (new_entity + update) trigger exactly one index build."""
        from kanka_wiki_updater.review.web import entity_index as ei

        ei._invalidate_entity_index()

        mock_client = mock.MagicMock()
        mock_client.create_character.return_value = {'data': {'id': 1234, 'entity_id': 500}}
        mock_client.get_relations.return_value = []
        mock_client.create_relation.return_value = {'data': {'id': 9}}

        build_calls = []

        def fake_build(client):
            build_calls.append(1)
            return {42: {'name': 'Kael Ironfist', 'kind': 'character', 'local_id': 101}}

        with (
            mock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            mock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=fake_build,
            ),
        ):
            # Proposal 0: new_entity 'Vexara the Veiled'
            r0 = app_with_queue.post('/api/proposals/pid-0/status', json={'status': 'approved_all'})
            assert r0.status_code == 200
            # Proposal 1: update 'Kael Ironfist' with relation -> Vexara
            r1 = app_with_queue.post('/api/proposals/pid-1/status', json={'status': 'approved_all'})
            assert r1.status_code == 200

        # The expensive paginated index build happened exactly once.
        assert len(build_calls) == 1

        # The created entity was inserted into the shared cache.
        index, name_map = ei._entity_index_cache[0], ei._entity_index_cache[1]
        assert name_map.get('vexara the veiled') == 500
        assert index[500]['name'] == 'Vexara the Veiled'

        # Proposal 1's relation target resolved against the shared cache and
        # pointed at the entity created moments earlier in the same batch.
        mock_client.create_relation.assert_called_once_with(42, 500, 'ally', 'cautious trust')

    def test_invalidate_drops_cache(self, app_with_queue):
        """_invalidate_entity_index clears the module-level cache (revert hook)."""
        from kanka_wiki_updater.review.web import entity_index as ei

        ei._invalidate_entity_index()
        mock_client = mock.MagicMock()
        with mock.patch(
            'kanka_wiki_updater.core.entity_match.build_entity_index',
            return_value={42: {'name': 'Kael Ironfist'}},
        ):
            ei._shared_entity_index(mock_client)
        assert ei._entity_index_cache is not None
        ei._invalidate_entity_index()
        assert ei._entity_index_cache is None


# ── get_relations memoization (sync_engine layer) ─────────────────────────


def _update_proposal(relation_changes):
    return {
        'proposal_type': 'update',
        'entity_name': 'Kael Ironfist',
        'entity_kind': 'character',
        'entity_id': '42',
        'entity_local_id': 101,
        'proposed_entry': '<p>Updated synopsis.</p>',
        'relation_changes': relation_changes,
    }


_KAEL_CACHE = (
    {42: {'name': 'Kael Ironfist'}, 7: {'name': 'B'}, 8: {'name': 'C'}},
    {'kael ironfist': 42, 'b': 7, 'c': 8},
)


class TestRelationMemoization:
    def test_nonmutating_changes_share_one_fetch(self):
        """Skipped rc's (unresolvable target) don't refetch the owner's relations."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = mock.MagicMock()
        client.get_relations.return_value = []
        proposal = _update_proposal(
            [
                {'action': 'create', 'relation': 'ally', 'target_name': 'Ghost', 'attitude': None},
                {'action': 'delete', 'relation': 'ally', 'target_name': 'Ghost', 'attitude': None},
            ]
        )

        result = apply_proposal(client, proposal, _KAEL_CACHE)

        # Both rc's resolved the same owner (42) and neither mutated anything.
        assert client.get_relations.call_count == 1
        assert client.get_relations.call_args_list == [mock.call(42)]
        # Neither target resolved -> both skipped with warnings.
        assert len(result.get('warnings', [])) == 2

    def test_mutation_invalidates_memo(self):
        """After a successful create, the next rc on the same owner refetches."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = mock.MagicMock()
        client.get_relations.return_value = []
        client.create_relation.return_value = {'data': {'id': 1}}
        proposal = _update_proposal(
            [
                {'action': 'create', 'relation': 'ally', 'target_name': 'B', 'attitude': None},
                {'action': 'create', 'relation': 'foe', 'target_name': 'C', 'attitude': None},
            ]
        )

        result = apply_proposal(client, proposal, _KAEL_CACHE)

        # First create mutates the list -> memo popped -> second rc refetches.
        assert client.get_relations.call_count == 2
        assert client.create_relation.call_args_list == [
            mock.call(42, 7, 'ally', None),
            mock.call(42, 8, 'foe', None),
        ]
        assert result['ok'] is True

    def test_stale_memo_not_used_after_delete(self):
        """A delete pops the memo so a later rc sees fresh state."""
        from kanka_wiki_updater.sync.sync_engine import apply_proposal

        client = mock.MagicMock()
        # Owner 42 has one relation: 42 -> 7 (id 55).
        client.get_relations.side_effect = [
            [{'relation': 'ally', 'target_id': 7, 'owner_id': 42, 'id': 55}],
            [],
        ]
        proposal = _update_proposal(
            [
                {'action': 'delete', 'relation': 'ally', 'target_name': 'B', 'attitude': None},
                {'action': 'delete', 'relation': 'ally', 'target_name': 'B', 'attitude': None},
            ]
        )

        apply_proposal(client, proposal, _KAEL_CACHE)

        # First delete mutates -> memo popped -> second rc refetches (now empty).
        assert client.get_relations.call_count == 2
        client.delete_relation.assert_called_once_with(42, 55)
