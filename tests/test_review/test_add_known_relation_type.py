"""Tests for ``add_known_relation_type`` return contract (audit item 10)
and the ``_get_tracker`` seeding-failure fallback (audit item 11)."""

import logging
from unittest import mock as umock

import pytest

from kanka_wiki_updater.review import queue_manager as qm


@pytest.fixture
def fresh_tracker(state_db, monkeypatch):
    """Reset the module-level tracker so each test builds against the tmp DB."""
    monkeypatch.setattr(qm, '_tracker', None)
    yield
    qm._tracker = None


class TestAddKnownRelationType:
    def test_empty_label_returns_false_and_changes_nothing(self, fresh_tracker):
        before = dict(qm._get_tracker().known_types)
        assert qm.add_known_relation_type('') is False
        assert dict(qm._get_tracker().known_types) == before

    def test_whitespace_label_returns_false_and_changes_nothing(self, fresh_tracker):
        before = dict(qm._get_tracker().known_types)
        assert qm.add_known_relation_type('   ') is False
        assert dict(qm._get_tracker().known_types) == before

    def test_valid_label_returns_true_and_increments(self, fresh_tracker):
        label = 'Zephyr Bond'
        assert qm.add_known_relation_type(label) is True
        tracker = qm._get_tracker()
        assert label in tracker.known_types
        assert tracker.known_types[label] == 1

    def test_valid_label_is_stripped(self, fresh_tracker):
        assert qm.add_known_relation_type('  Zephyr Bond  ') is True
        assert 'Zephyr Bond' in qm._get_tracker().known_types


class TestGetTrackerFallback:
    def test_seeding_failure_still_returns_tracker_with_warning(self, state_db, monkeypatch, caplog):
        """Audit item 11: a corrupt/unseedable DB must fall back to a fresh
        tracker — but visibly, via a logged warning."""
        monkeypatch.setattr(qm, '_tracker', None)
        monkeypatch.setattr(qm, 'ensure_seeded', umock.Mock(side_effect=RuntimeError('corrupt db')))
        with caplog.at_level(logging.WARNING, logger='kanka_wiki_updater.review.queue_manager'):
            tracker = qm._get_tracker()
        assert tracker is not None
        assert any('tracker seeding/load failed' in r.message for r in caplog.records)
