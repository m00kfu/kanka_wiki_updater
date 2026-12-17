"""Tests for config module — load_config(), validation, defaults, compat layer."""

from pathlib import Path

import pytest

from kanka_wiki_updater.core.config import _require, load_config

BASE_ENV = {'KANKA_TOKEN': 'test-token', 'KANKA_CAMPAIGN_ID': '1'}


def _env(**overrides):
    return {**BASE_ENV, **overrides}


class TestRequire:
    def test_require_returns_value_when_set(self):
        assert _require({'VAR': 'hello'}, 'VAR') == 'hello'

    def test_require_raises_when_missing(self):
        with pytest.raises(RuntimeError) as exc_info:
            _require({}, 'NONEXISTENT_CONFIG_VAR_XYZ')
        assert "Missing required setting 'NONEXISTENT_CONFIG_VAR_XYZ'" in str(exc_info.value)


class TestDefaults:
    def test_kanka_base_url_defaults(self):
        assert load_config(_env()).kanka_base_url == 'https://api.kanka.io/1.0/'

    def test_llm_base_url_defaults(self):
        assert load_config(_env()).llm_base_url == 'http://localhost:1234/v1'

    def test_llm_model_and_api_key_default_empty(self):
        cfg = load_config(_env())
        assert cfg.llm_model == ''
        assert cfg.llm_api_key == ''

    def test_kanka_request_interval_defaults(self):
        assert load_config(_env()).kanka_request_interval == 2.1

    def test_kanka_burst_tokens_defaults(self):
        assert load_config(_env()).kanka_burst_tokens == 10

    def test_llm_timeout_defaults(self):
        assert load_config(_env()).llm_timeout_seconds == 600

    def test_missing_required_raises(self):
        with pytest.raises(RuntimeError):
            load_config({'KANKA_TOKEN': 'x'})  # no campaign id


class TestSessionJournalTypes:
    def test_unset_fetches_all(self):
        # Neither new nor old env var set → no filter (ingest ALL types)
        assert load_config(_env()).session_journal_types == []

    def test_explicit_empty_fetches_all(self):
        assert load_config(_env(SESSION_JOURNAL_TYPES='')).session_journal_types == []

    def test_parses_comma_separated(self):
        cfg = load_config(_env(SESSION_JOURNAL_TYPES='Session,One Shot,Draft'))
        assert cfg.session_journal_types == ['Session', 'One Shot', 'Draft']

    def test_whitespace_stripped_and_empties_dropped(self):
        cfg = load_config(_env(SESSION_JOURNAL_TYPES=' Session , , Draft '))
        assert cfg.session_journal_types == ['Session', 'Draft']

    def test_session_journal_type_old_name_still_works(self):
        cfg = load_config(_env(SESSION_JOURNAL_TYPE='Session,Draft'))
        assert cfg.session_journal_types == ['Session', 'Draft']

    def test_session_journal_types_new_overrides_old(self):
        cfg = load_config(_env(SESSION_JOURNAL_TYPE='OldType', SESSION_JOURNAL_TYPES='NewType1,NewType2'))
        assert cfg.session_journal_types == ['NewType1', 'NewType2']


class TestNumericParsing:
    def test_custom_values(self):
        cfg = load_config(_env(LLM_MAX_TOKENS='8192', LLM_TIMEOUT_SECONDS='300'))
        assert cfg.llm_max_tokens == 8192
        assert cfg.llm_timeout_seconds == 300

    def test_empty_numeric_falls_back_to_default(self):
        assert load_config(_env(LLM_MAX_TOKENS='')).llm_max_tokens == 4096

    def test_malformed_llm_max_tokens_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(LLM_MAX_TOKENS='abc'))
        assert 'LLM_MAX_TOKENS' in str(exc_info.value)

    def test_malformed_llm_temperature_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(LLM_TEMPERATURE='hot'))
        assert 'LLM_TEMPERATURE' in str(exc_info.value)


class TestProviderValidation:
    def test_gemini_without_key_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(LLM_PROVIDER='gemini', GEMINI_API_KEY=''))
        assert 'GEMINI_API_KEY' in str(exc_info.value)

    def test_gemini_with_key_ok(self):
        cfg = load_config(_env(LLM_PROVIDER='gemini', GEMINI_API_KEY='sk-test'))
        assert cfg.llm_provider == 'gemini'

    def test_opencode_without_key_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(LLM_PROVIDER='opencode', OPENCODE_API_KEY=''))
        assert 'OPENCODE_API_KEY' in str(exc_info.value)

    def test_local_ok_without_keys(self):
        assert load_config(_env()).llm_provider == 'local'

    @pytest.mark.parametrize('legacy', ['lmstudio', 'strata'])
    def test_legacy_provider_ids_raise_merge_hint(self, legacy):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(LLM_PROVIDER=legacy))
        assert 'merged into' in str(exc_info.value)
        assert 'local' in str(exc_info.value)


class TestBatchLimit:
    def test_batch_limit_parses_int(self):
        assert load_config(_env(JOURNAL_BATCH_LIMIT='50')).journal_batch_limit == 50

    def test_batch_limit_none_when_empty(self):
        assert load_config(_env(JOURNAL_BATCH_LIMIT='', SESSION_JOURNAL_TYPES='')).journal_batch_limit is None

    def test_batch_limit_auto_set_for_multiple_types(self):
        cfg = load_config(_env(SESSION_JOURNAL_TYPES='Session,Draft'))
        assert cfg.journal_batch_limit == 1

    def test_explicit_batch_limit_overrides_auto(self):
        cfg = load_config(_env(SESSION_JOURNAL_TYPES='Session,Draft', JOURNAL_BATCH_LIMIT='50'))
        assert cfg.journal_batch_limit == 50

    def test_malformed_batch_limit_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(JOURNAL_BATCH_LIMIT='abc'))
        assert 'JOURNAL_BATCH_LIMIT' in str(exc_info.value)


class TestThinkingLevel:
    def test_default_unset(self):
        assert load_config(_env()).llm_thinking_level == ''

    def test_empty_string_unset(self):
        assert load_config(_env(LLM_THINKING_LEVEL='')).llm_thinking_level == ''

    @pytest.mark.parametrize('level', ['off', 'minimal', 'low', 'medium', 'high'])
    def test_valid_values_accepted(self, level):
        cfg = load_config(_env(LLM_THINKING_LEVEL=level))
        assert cfg.llm_thinking_level == level

    def test_case_insensitive(self):
        cfg = load_config(_env(LLM_THINKING_LEVEL='MEDIUM'))
        assert cfg.llm_thinking_level == 'medium'

    def test_whitespace_stripped(self):
        cfg = load_config(_env(LLM_THINKING_LEVEL=' low '))
        assert cfg.llm_thinking_level == 'low'

    def test_invalid_value_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(LLM_THINKING_LEVEL='bogus'))
        assert 'LLM_THINKING_LEVEL' in str(exc_info.value)
        assert 'off, minimal, low, medium, high' in str(exc_info.value)


class TestGenerateRelations:
    def test_default_false(self):
        assert load_config(_env()).generate_relations is False

    def test_empty_string_false(self):
        assert load_config(_env(GENERATE_RELATIONS='')).generate_relations is False

    def test_explicit_true(self):
        assert load_config(_env(GENERATE_RELATIONS='true')).generate_relations is True

    def test_one_enables(self):
        assert load_config(_env(GENERATE_RELATIONS='1')).generate_relations is True

    def test_false_disables(self):
        assert load_config(_env(GENERATE_RELATIONS='false')).generate_relations is False

    def test_zero_disables(self):
        assert load_config(_env(GENERATE_RELATIONS='0')).generate_relations is False


class TestDataDir:
    def test_explicit_honored(self, tmp_path):
        cfg = load_config(_env(DATA_DIR=str(tmp_path)))
        assert cfg.data_dir == tmp_path

    def test_default_when_unset(self):
        # No DATA_DIR and no legacy project-root data/ dir in this repo.
        cfg = load_config(_env())
        assert cfg.data_dir == Path.home() / '.local' / 'share' / 'kanka_wiki_updater'


class TestCustomEnv:
    def test_custom_kanka_base_url(self):
        assert load_config(_env(KANKA_BASE_URL='http://localhost:8080')).kanka_base_url == 'http://localhost:8080'

    def test_custom_llm_base_url(self):
        cfg = load_config(_env(LLM_BASE_URL='http://localhost:8080/v1'))
        assert cfg.llm_base_url == 'http://localhost:8080/v1'

    def test_custom_llm_model_and_api_key(self):
        cfg = load_config(_env(LLM_MODEL='my-model', LLM_API_KEY='secret'))
        assert cfg.llm_model == 'my-model'
        assert cfg.llm_api_key == 'secret'

    def test_custom_kanka_request_interval(self):
        cfg = load_config(_env(KANKA_REQUEST_INTERVAL='0.5'))
        assert cfg.kanka_request_interval == 0.5

    def test_custom_kanka_burst_tokens(self):
        cfg = load_config(_env(KANKA_BURST_TOKENS='25'))
        assert cfg.kanka_burst_tokens == 25

    def test_malformed_kanka_burst_tokens_raises(self):
        with pytest.raises(ValueError):
            load_config(_env(KANKA_BURST_TOKENS='abc'))

    def test_zero_kanka_request_interval_disables_pacing(self):
        cfg = load_config(_env(KANKA_REQUEST_INTERVAL='0'))
        assert cfg.kanka_request_interval == 0

    def test_malformed_kanka_request_interval_raises(self):
        with pytest.raises(ValueError) as exc_info:
            load_config(_env(KANKA_REQUEST_INTERVAL='fast'))
        assert 'KANKA_REQUEST_INTERVAL' in str(exc_info.value)


class TestCompatLayer:
    def test_module_constants_match_config(self):
        # Import happens after conftest sets KANKA_TOKEN/KANKA_CAMPAIGN_ID.
        import kanka_wiki_updater.core.config as config_mod

        assert config_mod.KANKA_TOKEN == 'test-token' or config_mod.KANKA_TOKEN
        assert config_mod.KANKA_BASE_URL == 'https://api.kanka.io/1.0/'
        assert config_mod.KANKA_REQUEST_INTERVAL == 2.1
        assert config_mod.LLM_TIMEOUT_SECONDS == 600
        assert config_mod._config.llm_thinking_level == config_mod.LLM_THINKING_LEVEL
        assert config_mod.LLM_THINKING_LEVEL in ('', 'off', 'minimal', 'low', 'medium', 'high')
        assert isinstance(config_mod.SESSION_JOURNAL_TYPES, list)
        assert config_mod.GENERATE_RELATIONS is True  # forced by conftest mock_env
        assert isinstance(config_mod.DATA_DIR, str)
        assert config_mod._config.data_dir == Path(config_mod.DATA_DIR)
