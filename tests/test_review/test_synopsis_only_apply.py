"""H3 regression: synopsis-only approval must NOT apply relation changes.

`approved_synopsis_only` syncs the synopsis but leaves relations untouched;
`approved_all` still applies everything.
"""

from unittest import mock as umock


def _load_queue():
    from kanka_wiki_updater.review.queue_manager import load_queue as _lmq

    return _lmq()['proposals']


class TestSynopsisOnlySkipsRelations:
    def test_synopsis_only_applies_synopsis_but_not_relations(self, app_with_queue):
        """approved_synopsis_only → update_entity_entry called, relation APIs untouched."""
        from kanka_wiki_updater.review.web import entity_index as ei

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []

        with (
            umock.patch.object(ei, '_entity_index_cache', None),
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {42: {'name': 'Kael Ironfist'}},
            ),
        ):
            # Queue index 1 (seeded by mock_queue) is the 'Kael Ironfist' update
            # proposal carrying one relation_change (create ally -> Vexara).
            resp = app_with_queue.post('/api/proposals/pid-1/status', json={'status': 'approved_synopsis_only'})

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['ok'] is True

        # Synopsis was synced...
        mock_client.update_entity_entry.assert_called_once()
        # ...but no relation API was touched.
        mock_client.create_relation.assert_not_called()
        mock_client.delete_relation.assert_not_called()
        mock_client.update_relation.assert_not_called()

        # The result message reflects the skipped relations.
        sync = data.get('sync', {})
        assert 'Skipped 1 relation change(s)' in sync.get('message', '')

        # Proposal is applied in the queue.
        assert _load_queue()[1]['status'] == 'applied'

    def test_approved_all_still_applies_relations(self, app_with_queue):
        """approved_all keeps the full-apply behaviour (relation create called)."""
        from kanka_wiki_updater.review.web import entity_index as ei

        mock_client = umock.MagicMock()
        mock_client.get_relations.return_value = []

        with (
            umock.patch.object(ei, '_entity_index_cache', None),
            umock.patch('kanka_wiki_updater.review.web.deps.KankaClient', return_value=mock_client),
            umock.patch(
                'kanka_wiki_updater.core.entity_match.build_entity_index',
                side_effect=lambda c: {
                    42: {'name': 'Kael Ironfist'},
                    99: {'name': 'Vexara the Veiled'},
                },
            ),
        ):
            resp = app_with_queue.post('/api/proposals/pid-1/status', json={'status': 'approved_all'})

        assert resp.status_code == 200
        mock_client.update_entity_entry.assert_called_once()
        mock_client.create_relation.assert_called_once()

    def test_apply_proposal_apply_relations_default_true(self):
        """Engine-level default keeps full apply for existing callers."""
        import inspect

        from kanka_wiki_updater.sync import sync_engine

        sig = inspect.signature(sync_engine.apply_proposal)
        assert sig.parameters['apply_relations'].default is True
