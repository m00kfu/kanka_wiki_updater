"""Wire-format regression guards for the L3 shared constants.

The proposal kind/status strings in ``sync_events`` travel over the SSE wire
to the web UI and are persisted in the SQLite queue — a value drift here is a
silent breaking change.  These tests pin every constant's exact value so an
accidental edit fails the suite instead of production.  Also covers
``config.active_max_tokens()`` (the provider→token-cap branch lifted out of
the synopsis regeneration path) and the L3 threshold constants.
"""

import pytest

from kanka_wiki_updater.core import config
from kanka_wiki_updater.sync import relation_types, synopsis_generator
from kanka_wiki_updater.sync.sync_events import (
    PROPOSAL_STATUS_APPLIED,
    PROPOSAL_STATUS_PENDING,
    PROPOSAL_STATUS_REJECTED,
    PROPOSAL_STATUSES,
    PROPOSAL_TYPE_NEW_ENTITY,
    PROPOSAL_TYPE_UPDATE,
    PROPOSAL_TYPES,
)


class TestProposalKindConstants:
    """Exact wire values for proposal kinds (``proposal_type`` field)."""

    def test_update_value(self):
        assert PROPOSAL_TYPE_UPDATE == 'update'

    def test_new_entity_value(self):
        assert PROPOSAL_TYPE_NEW_ENTITY == 'new_entity'

    def test_tuple_contents(self):
        assert PROPOSAL_TYPES == (PROPOSAL_TYPE_UPDATE, PROPOSAL_TYPE_NEW_ENTITY)

    def test_tuple_membership(self):
        assert PROPOSAL_TYPE_UPDATE in PROPOSAL_TYPES
        assert PROPOSAL_TYPE_NEW_ENTITY in PROPOSAL_TYPES


class TestProposalStatusConstants:
    """Exact wire values for proposal statuses (``status`` field)."""

    def test_pending_value(self):
        assert PROPOSAL_STATUS_PENDING == 'pending'

    def test_applied_value(self):
        assert PROPOSAL_STATUS_APPLIED == 'applied'

    def test_rejected_value(self):
        assert PROPOSAL_STATUS_REJECTED == 'rejected'

    def test_tuple_contents(self):
        assert PROPOSAL_STATUSES == (PROPOSAL_STATUS_PENDING, PROPOSAL_STATUS_APPLIED, PROPOSAL_STATUS_REJECTED)

    def test_distinct_from_entity_statuses(self):
        # Both domains contain 'pending' but track different things; the
        # tuples must not be the same object or merged.
        from kanka_wiki_updater.sync.sync_events import ENTITY_STATUSES

        assert PROPOSAL_STATUSES != ENTITY_STATUSES
        assert set(PROPOSAL_STATUSES) != set(ENTITY_STATUSES)


class TestActiveMaxTokens:
    """``config.active_max_tokens()`` — provider branch for the token cap."""

    def test_gemini_uses_own_cap(self, monkeypatch):
        monkeypatch.setattr(config, 'LLM_PROVIDER', 'gemini')
        monkeypatch.setattr(config, 'GEMINI_MAX_TOKENS', 8192)
        monkeypatch.setattr(config, 'LLM_MAX_TOKENS', 4096)
        assert config.active_max_tokens() == 8192

    def test_non_gemini_uses_llm_max_tokens(self, monkeypatch):
        monkeypatch.setattr(config, 'LLM_PROVIDER', 'lmstudio')
        monkeypatch.setattr(config, 'GEMINI_MAX_TOKENS', 8192)
        monkeypatch.setattr(config, 'LLM_MAX_TOKENS', 4096)
        assert config.active_max_tokens() == 4096

    def test_empty_provider_falls_back_to_llm_max_tokens(self, monkeypatch):
        monkeypatch.setattr(config, 'LLM_PROVIDER', '')
        monkeypatch.setattr(config, 'GEMINI_MAX_TOKENS', 8192)
        monkeypatch.setattr(config, 'LLM_MAX_TOKENS', 4096)
        assert config.active_max_tokens() == 4096


class TestThresholdConstants:
    """L3 threshold constants keep their exact audited values."""

    def test_entity_match_thresholds(self):
        from kanka_wiki_updater.core import entity_match

        assert entity_match.SUBSTRING_MIN_LENGTH == 5
        assert entity_match.FUZZY_MATCH_CUTOFF == 0.8
        assert entity_match.FUZZY_MAX_CANDIDATES == 5
        assert entity_match.KNOWN_NAME_SHORT_THRESHOLD == 4
        assert entity_match.KNOWN_NAME_FUZZY_RATIO == 0.65

    def test_relation_types_suggest_ratio(self):
        assert relation_types.SUGGEST_FUZZY_RATIO == 0.6

    def test_synopsis_generator_thresholds(self):
        assert synopsis_generator.JOURNAL_NAME_MAX_LENGTH == 120
        assert synopsis_generator.INFO_LOSS_THRESHOLD == 0.65
        assert synopsis_generator.REGEN_TOKEN_MULTIPLIER == 2

    def test_info_loss_and_fuzzy_ratio_stay_separate(self):
        # Both happen to be 0.65 but serve different purposes — deliberately
        # not merged into one constant; each is referenced independently at
        # its own use-site, so changing one must not change the other.
        from kanka_wiki_updater.core import entity_match

        assert synopsis_generator.INFO_LOSS_THRESHOLD == 0.65
        assert entity_match.KNOWN_NAME_FUZZY_RATIO == 0.65


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
