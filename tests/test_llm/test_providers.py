"""Tests for Gemini provider integration."""

from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from kanka_wiki_updater.llm.providers import (
    LLMError,
    _extract_json,
    _log_usage,
    chat_json,
    gemini_chat,
    lmstudio_chat,
    strata_chat,
)


class TestExtractJson:
    """Shared JSON extraction tests -- work for any provider."""

    def test_extract_json_valid(self):
        text = '{"updated_entry": "Hello", "change_summary": "Test"}'
        result = _extract_json(text)
        assert result == {'updated_entry': 'Hello', 'change_summary': 'Test'}

    def test_extract_json_with_markdown_fence(self):
        text = '```json\n{"updated_entry": "Hello"}\n```'
        result = _extract_json(text)
        assert result == {'updated_entry': 'Hello'}

    def test_extract_json_no_json_raises(self):
        with pytest.raises(LLMError):
            _extract_json('Just plain text, no JSON here')

    def test_extract_json_truncation_warning(self):
        import kanka_wiki_updater.core.config as config_mod

        original_max_tokens = config_mod.LLM_MAX_TOKENS
        try:
            config_mod.LLM_MAX_TOKENS = 1024
            text = '{"updated_entry": "Cut off", "change_summary": ""}'
            result = _extract_json(text, finish_reason='length')
            assert '[TRUNCATED:' in result.get('change_summary', '')
            assert result.get('truncated') is True
        finally:
            config_mod.LLM_MAX_TOKENS = original_max_tokens

    def test_extract_json_heuristic_truncation(self):
        """Trailing comma-space triggers truncation heuristic even without finish_reason."""
        text = '{"updated_entry": "He cut off, ", "change_summary": ""}'
        result = _extract_json(text)
        assert '[TRUNCATED:' in (result.get('change_summary') or '') or result.get('truncated') is True

    def test_extract_json_not_truncated_clean_text(self):
        """Clean synopsis ending with period does not trigger truncation heuristic."""
        text = '{"updated_entry": "He is a good man.", "change_summary": ""}'
        result = _extract_json(text)
        assert result.get('truncated') is not True

    def test_extract_json_not_truncated_no_finish_reason(self):
        """Without finish_reason and clean text, no truncation flag."""
        text = '{"updated_entry": "Hello world", "change_summary": ""}'
        result = _extract_json(text)
        assert 'truncated' not in result

    def test_extract_json_with_escaped_quotes(self):
        text = '{"updated_entry": "She said \\"hello\\""}'
        result = _extract_json(text)
        assert result['updated_entry'] == 'She said "hello"'


class TestGeminiChat:
    """Tests for the Gemini provider implementation."""

    @pytest.fixture(autouse=True)
    def setup_gemini_env(self):
        import kanka_wiki_updater.core.config as config_mod
        import kanka_wiki_updater.llm.providers as llm_mod

        self._orig_provider = config_mod.LLM_PROVIDER
        self._orig_key = config_mod.GEMINI_API_KEY
        self._orig_llm_provider = getattr(llm_mod, 'LLM_PROVIDER', None)
        self._orig_gemini_key = getattr(llm_mod, 'GEMINI_API_KEY', None)

        try:
            with patch('kanka_wiki_updater.llm.providers.config') as mock_cfg:
                mock_cfg.LLM_PROVIDER = 'gemini'
                mock_cfg.GEMINI_API_KEY = 'test-key'
                # Also set on the module-level cached variables where they're consumed
                import kanka_wiki_updater.llm.providers as llm_mod2

                llm_mod2.GEMINI_API_KEY = 'test-key'
                llm_mod2.LLM_PROVIDER = 'gemini'

                yield
        finally:
            config_mod.LLM_PROVIDER = self._orig_provider
            config_mod.GEMINI_API_KEY = self._orig_key
            import kanka_wiki_updater.llm.providers as llm_mod3

            if self._orig_llm_provider is not None:
                llm_mod3.LLM_PROVIDER = self._orig_llm_provider
            else:
                delattr(llm_mod3, 'LLM_PROVIDER')
            if self._orig_gemini_key is not None:
                llm_mod3.GEMINI_API_KEY = self._orig_gemini_key
            else:
                delattr(llm_mod3, 'GEMINI_API_KEY')

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_success(self, mock_post):
        """Successful Gemini response returns parsed JSON."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': [{'text': '{"updated_entry": "Test", "change_summary": "OK"}'}]},
                    'finishReason': 'STOP',
                }
            ],
        }
        mock_post.return_value = mock_response

        result = gemini_chat('system prompt', 'user prompt')
        assert result == {'updated_entry': 'Test', 'change_summary': 'OK'}

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_with_system_instruction(self, mock_post):
        """System prompt is sent as system_instruction."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': [{'text': '{"updated_entry": "X"}'}]},
                    'finishReason': 'STOP',
                }
            ],
        }
        mock_post.return_value = mock_response

        gemini_chat('my system prompt', 'user message')

        call_args = mock_post.call_args
        payload = call_args.kwargs['json']
        assert payload['system_instruction'] == {
            'role': 'model',
            'parts': [{'text': 'my system prompt'}],
        }

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_no_system_prompt(self, mock_post):
        """No system_instruction key when system_prompt is empty."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': [{'text': '{"updated_entry": "X"}'}]},
                    'finishReason': 'STOP',
                }
            ],
        }
        mock_post.return_value = mock_response

        gemini_chat('', 'user message')

        call_args = mock_post.call_args
        payload = call_args.kwargs['json']
        assert 'system_instruction' not in payload

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_truncation(self, mock_post):
        """MAX_TOKENS finish reason maps to truncation warning."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': [{'text': '{"updated_entry": "Cut", "change_summary": ""}'}]},
                    'finishReason': 'MAX_TOKENS',
                }
            ],
        }
        mock_post.return_value = mock_response

        result = gemini_chat('system', 'user')
        assert '[TRUNCATED:' in result['change_summary']

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_no_api_key(self, mock_post):
        """Raises LLMError when API key is empty."""
        import kanka_wiki_updater.llm.providers as llm_mod

        original_key = getattr(llm_mod.config, 'GEMINI_API_KEY', None)
        try:
            # Patch at the point of consumption (llm_providers.config), not on config.py directly
            llm_mod.config.GEMINI_API_KEY = ''
            with pytest.raises(LLMError) as exc_info:
                gemini_chat('system', 'user')
            assert 'GEMINI_API_KEY' in str(exc_info.value)
        finally:
            if original_key is not None:
                llm_mod.config.GEMINI_API_KEY = original_key

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_401_error(self, mock_post):
        """401 response raises LLMError with clear message."""
        resp = MagicMock()
        resp.status_code = 401
        mock_post.return_value = resp

        with pytest.raises(LLMError) as exc_info:
            gemini_chat('system', 'user')
        assert 'invalid or expired API key' in str(exc_info.value)

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_403_error(self, mock_post):
        """403 response raises LLMError with quota message."""
        resp = MagicMock()
        resp.status_code = 403
        mock_post.return_value = resp

        with pytest.raises(LLMError) as exc_info:
            gemini_chat('system', 'user')
        assert 'quota exceeded' in str(exc_info.value).lower() or 'not enabled' in str(exc_info.value).lower()

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_429_error(self, mock_post):
        """429 response raises LLMError with rate limit message."""
        resp = MagicMock()
        resp.status_code = 429
        mock_post.return_value = resp

        with pytest.raises(LLMError) as exc_info:
            gemini_chat('system', 'user')
        assert 'rate limit' in str(exc_info.value).lower()

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_chat_empty_response(self, mock_post):
        """Empty content raises LLMError."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': []},
                    'finishReason': 'STOP',
                }
            ],
        }
        mock_post.return_value = mock_response

        with pytest.raises(LLMError) as exc_info:
            gemini_chat('system', 'user')
        assert 'no parts' in str(exc_info.value).lower() or 'empty content' in str(exc_info.value).lower()

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_logs_mapped_finish_reason(self, mock_post, capsys):
        """MAX_TOKENS is logged as finish_reason=length, not the raw Gemini value."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': [{'text': '{"updated_entry": "X"}'}]},
                    'finishReason': 'MAX_TOKENS',
                }
            ],
        }
        mock_post.return_value = mock_response

        gemini_chat('system', 'user')
        err = capsys.readouterr().err
        assert 'finish_reason=length' in err


class TestLmStudioChat:
    """Tests for the LM Studio provider (unchanged behavior)."""

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_lmstudio_chat_success(self, mock_post):
        """Successful LM Studio response returns parsed JSON."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'choices': [
                {
                    'message': {'content': '{"updated_entry": "Test"}'},
                    'finish_reason': 'stop',
                }
            ],
        }
        mock_post.return_value = mock_response

        result = lmstudio_chat('system prompt', 'user prompt')
        assert result == {'updated_entry': 'Test'}

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_lmstudio_chat_connection_error(self, mock_post):
        """Connection failure raises a helpful LLMError (parity with strata)."""
        import requests as requests_lib

        mock_post.side_effect = requests_lib.exceptions.ConnectionError('connection refused')

        with pytest.raises(LLMError, match='Could not connect to LM Studio'):
            lmstudio_chat('system', 'user')


class TestThinkingLevel:
    """LLM_THINKING_LEVEL maps to the OpenAI `reasoning_effort` request param."""

    @pytest.fixture(autouse=True)
    def isolate_thinking_level(self):
        """Isolate from the developer's .env; restore on teardown."""
        import kanka_wiki_updater.core.config as config_mod

        self._orig = config_mod.LLM_THINKING_LEVEL
        config_mod.LLM_THINKING_LEVEL = ''
        yield
        config_mod.LLM_THINKING_LEVEL = self._orig

    @staticmethod
    def _chat_response():
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'choices': [
                {
                    'message': {'content': '{"updated_entry": "Test"}'},
                    'finish_reason': 'stop',
                }
            ],
        }
        return mock_response

    @pytest.mark.parametrize('level', ['minimal', 'low', 'medium', 'high'])
    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_openai_providers_send_reasoning_effort(self, mock_post, level):
        """A set level is sent verbatim as reasoning_effort."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.LLM_THINKING_LEVEL = level
        mock_post.return_value = self._chat_response()

        lmstudio_chat('system', 'user')
        sent = mock_post.call_args.kwargs['json']
        assert sent['reasoning_effort'] == level

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_off_sends_no_param(self, mock_post):
        """'off' omits the parameter entirely (provider default)."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.LLM_THINKING_LEVEL = 'off'
        mock_post.return_value = self._chat_response()

        lmstudio_chat('system', 'user')
        sent = mock_post.call_args.kwargs['json']
        assert 'reasoning_effort' not in sent

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_unset_sends_no_param(self, mock_post):
        """Unset keeps requests byte-identical to pre-setting behaviour."""
        mock_post.return_value = self._chat_response()

        lmstudio_chat('system', 'user')
        sent = mock_post.call_args.kwargs['json']
        assert 'reasoning_effort' not in sent

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_usage_log_includes_thinking_level(self, mock_post, capsys):
        """The stderr usage line records the active thinking level."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.LLM_THINKING_LEVEL = 'medium'
        mock_post.return_value = self._chat_response()

        lmstudio_chat('system', 'user')
        assert 'thinking=medium' in capsys.readouterr().err

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_usage_log_thinking_off_when_unset(self, mock_post, capsys):
        """Unset level logs as thinking=off."""
        mock_post.return_value = self._chat_response()

        lmstudio_chat('system', 'user')
        assert 'thinking=off' in capsys.readouterr().err

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_gemini_unaffected(self, mock_post):
        """Gemini is exempt: no reasoning_effort in generationConfig."""
        import kanka_wiki_updater.core.config as config_mod

        orig_key = config_mod.GEMINI_API_KEY
        config_mod.LLM_THINKING_LEVEL = 'medium'
        config_mod.GEMINI_API_KEY = 'test-key'
        try:
            mock_response = MagicMock()
            mock_response.json.return_value = {
                'candidates': [
                    {
                        'content': {'parts': [{'text': '{"updated_entry": "X"}'}]},
                        'finishReason': 'STOP',
                    }
                ],
            }
            mock_post.return_value = mock_response

            gemini_chat('system', 'user')
        finally:
            config_mod.GEMINI_API_KEY = orig_key

        payload = mock_post.call_args.kwargs['json']
        assert 'reasoning_effort' not in payload.get('generationConfig', {})
        assert 'reasoning_effort' not in payload


class TestStrataChat:
    """Tests for the Strata provider (local OpenAI-compatible server)."""

    @pytest.fixture(autouse=True)
    def restore_strata_config(self):
        import kanka_wiki_updater.core.config as config_mod
        import kanka_wiki_updater.llm.providers as llm_mod

        self._orig_base = config_mod.STRATA_BASE_URL
        self._orig_model = config_mod.STRATA_MODEL
        self._orig_key = config_mod.STRATA_API_KEY
        self._orig_provider = config_mod.LLM_PROVIDER
        # Isolate from the developer's .env: tests start keyless unless a test
        # opts in (the fixture restores the real value on teardown).
        config_mod.STRATA_API_KEY = ''
        llm_mod._strata_model_cache.clear()
        yield
        config_mod.STRATA_BASE_URL = self._orig_base
        config_mod.STRATA_MODEL = self._orig_model
        config_mod.STRATA_API_KEY = self._orig_key
        config_mod.LLM_PROVIDER = self._orig_provider
        llm_mod._strata_model_cache.clear()

    @staticmethod
    def _chat_response(content='{"updated_entry": "Test"}', finish_reason='stop'):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'choices': [
                {
                    'message': {'content': content},
                    'finish_reason': finish_reason,
                }
            ],
        }
        return mock_response

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_strata_chat_success_with_explicit_model(self, mock_post):
        """Successful Strata response returns parsed JSON; no auth header when keyless."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = 'my-local-model'
        mock_post.return_value = self._chat_response()

        result = strata_chat('system prompt', 'user prompt')
        assert result == {'updated_entry': 'Test'}

        headers = mock_post.call_args.kwargs.get('headers') or {}
        assert 'Authorization' not in headers
        sent = mock_post.call_args.kwargs['json']
        assert sent['model'] == 'my-local-model'
        assert sent['messages'][0] == {'role': 'system', 'content': 'system prompt'}

    @patch('kanka_wiki_updater.llm.providers.requests.get')
    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_strata_chat_autodetects_loaded_model(self, mock_post, mock_get):
        """Without STRATA_MODEL, the loaded model is discovered via GET /v1/models."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = ''
        mock_get_response = MagicMock()
        mock_get_response.json.return_value = {
            'data': [
                {'id': 'not-loaded-model', 'status': {'value': 'unloaded'}},
                {'id': 'qwen-loaded-model', 'status': {'value': 'loaded'}},
            ],
        }
        mock_get.return_value = mock_get_response
        mock_post.return_value = self._chat_response(content='{"updated_entry": "Auto"}')

        result = strata_chat('system', 'user')
        assert result == {'updated_entry': 'Auto'}
        assert mock_post.call_args.kwargs['json']['model'] == 'qwen-loaded-model'

        # Discovery is cached: a second call does not hit GET /v1/models again.
        strata_chat('system', 'user')
        assert mock_get.call_count == 1

    @patch('kanka_wiki_updater.llm.providers.requests.get')
    def test_strata_chat_autodetect_unreachable_server(self, mock_get):
        """Discovery failure raises a helpful LLMError."""
        import requests as requests_lib

        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = ''
        mock_get.side_effect = requests_lib.exceptions.ConnectionError('connection refused')

        with pytest.raises(LLMError, match='Could not reach the Strata server'):
            strata_chat('system', 'user')

    @staticmethod
    def _http_error_response(status_code):
        """Mock response whose raise_for_status() raises HTTPError like requests does."""
        import requests as requests_lib

        mock_response = MagicMock()
        mock_response.status_code = status_code
        error = requests_lib.exceptions.HTTPError(f'{status_code} error')
        error.response = mock_response
        mock_response.raise_for_status.side_effect = error
        return mock_response

    @patch('kanka_wiki_updater.llm.providers.requests.get')
    def test_strata_chat_autodetect_401_points_at_api_key(self, mock_get):
        """A 401 during discovery is an auth problem, not a reachability one."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = ''
        mock_get.return_value = self._http_error_response(401)

        with pytest.raises(LLMError, match='STRATA_API_KEY'):
            strata_chat('system', 'user')

    @patch('kanka_wiki_updater.llm.providers.requests.get')
    def test_strata_chat_autodetect_500_reports_status(self, mock_get):
        """Other HTTP errors report the status code, not 'could not reach'."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = ''
        mock_get.return_value = self._http_error_response(500)

        with pytest.raises(LLMError, match='HTTP 500'):
            strata_chat('system', 'user')

    @patch('kanka_wiki_updater.llm.providers.requests.get')
    def test_strata_chat_autodetect_no_models(self, mock_get):
        """Empty model list raises a helpful LLMError."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = ''
        mock_get_response = MagicMock()
        mock_get_response.json.return_value = {'data': []}
        mock_get.return_value = mock_get_response

        with pytest.raises(LLMError, match='returned no models'):
            strata_chat('system', 'user')

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_strata_chat_sends_bearer_auth_when_key_set(self, mock_post):
        """STRATA_API_KEY is sent as a Bearer token."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = 'my-local-model'
        config_mod.STRATA_API_KEY = 'secret-key'
        mock_post.return_value = self._chat_response(content='{"updated_entry": "Auth"}')

        result = strata_chat('system', 'user')
        assert result == {'updated_entry': 'Auth'}
        headers = mock_post.call_args.kwargs.get('headers') or {}
        assert headers.get('Authorization') == 'Bearer secret-key'

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_strata_chat_401_error(self, mock_post):
        """A 401 response explains how to configure STRATA_API_KEY."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = 'my-local-model'
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_post.return_value = mock_response

        with pytest.raises(LLMError, match='STRATA_API_KEY'):
            strata_chat('system', 'user')

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_strata_chat_connection_error(self, mock_post):
        """Connection failure raises a helpful LLMError."""
        import requests as requests_lib

        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = 'my-local-model'
        mock_post.side_effect = requests_lib.exceptions.ConnectionError('connection refused')

        with pytest.raises(LLMError, match='Could not connect to the Strata server'):
            strata_chat('system', 'user')

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_strata_chat_reasoning_model_empty_content(self, mock_post):
        """Reasoning-only output with finish_reason=stop raises a helpful error."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.STRATA_MODEL = 'my-local-model'
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'choices': [
                {
                    'message': {'content': '', 'reasoning_content': 'thinking...'},
                    'finish_reason': 'stop',
                }
            ],
        }
        mock_post.return_value = mock_response

        with pytest.raises(LLMError, match='reasoning text but no final answer'):
            strata_chat('system', 'user')

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_dispatcher_routes_to_strata(self, mock_post):
        """chat_json dispatches to strata_chat when LLM_PROVIDER=strata."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.LLM_PROVIDER = 'strata'
        config_mod.STRATA_MODEL = 'my-local-model'
        mock_post.return_value = self._chat_response(content='{"updated_entry": "Strata"}')

        result = chat_json('system', 'user')
        assert result == {'updated_entry': 'Strata'}
        assert mock_post.call_args.args[0] == f'{config_mod.STRATA_BASE_URL}/chat/completions'


class TestChatJsonDispatcher:
    """Tests for the dispatcher that routes to providers."""

    @pytest.fixture(autouse=True)
    def restore_provider(self):
        import kanka_wiki_updater.core.config as config_mod

        self._original = config_mod.LLM_PROVIDER
        yield
        config_mod.LLM_PROVIDER = self._original

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_dispatcher_routes_to_lmstudio_by_default(self, mock_post):
        """Default provider is LM Studio."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.LLM_PROVIDER = 'lmstudio'

        mock_response = MagicMock()
        mock_response.json.return_value = {
            'choices': [
                {
                    'message': {'content': '{"updated_entry": "X"}'},
                    'finish_reason': 'stop',
                }
            ],
        }
        mock_post.return_value = mock_response

        result = chat_json('system', 'user')
        assert result == {'updated_entry': 'X'}

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_dispatcher_routes_to_gemini(self, mock_post):
        """Gemini provider is used when configured."""
        import kanka_wiki_updater.core.config as config_mod
        import kanka_wiki_updater.llm.providers as llm_mod

        config_mod.LLM_PROVIDER = 'gemini'
        config_mod.GEMINI_API_KEY = 'test-key'
        # Also set on the module-level cached variables where they're consumed
        llm_mod.GEMINI_API_KEY = 'test-key'
        llm_mod.LLM_PROVIDER = 'gemini'

        mock_response = MagicMock()
        mock_response.json.return_value = {
            'candidates': [
                {
                    'content': {'parts': [{'text': '{"updated_entry": "Y"}'}]},
                    'finishReason': 'STOP',
                }
            ],
        }
        mock_post.return_value = mock_response

        result = chat_json('system', 'user')
        assert result == {'updated_entry': 'Y'}

    @patch('kanka_wiki_updater.llm.providers.requests.post')
    def test_dispatcher_uses_llm_temperature_default(self, mock_post):
        """chat_json resolves the default temperature from config.LLM_TEMPERATURE."""
        import kanka_wiki_updater.core.config as config_mod

        config_mod.LLM_PROVIDER = 'lmstudio'
        mock_response = MagicMock()
        mock_response.json.return_value = {
            'choices': [
                {
                    'message': {'content': '{"updated_entry": "X"}'},
                    'finish_reason': 'stop',
                }
            ],
        }
        mock_post.return_value = mock_response

        original_temp = config_mod.LLM_TEMPERATURE
        try:
            config_mod.LLM_TEMPERATURE = 0.77
            chat_json('system', 'user')
        finally:
            config_mod.LLM_TEMPERATURE = original_temp

        assert mock_post.call_args.kwargs['json']['temperature'] == 0.77


class TestConfigValidation:
    """Tests for config.load_config() validation logic (hermetic, no env patching)."""

    _BASE: ClassVar[dict] = {'KANKA_TOKEN': 'test-token', 'KANKA_CAMPAIGN_ID': '1'}

    def test_gemini_without_api_key_raises(self):
        """Setting LLM_PROVIDER=gemini without API key raises ValueError."""
        from kanka_wiki_updater.core.config import load_config

        env = {**self._BASE, 'LLM_PROVIDER': 'gemini', 'GEMINI_API_KEY': ''}
        with pytest.raises(ValueError) as exc_info:
            load_config(env)
        assert 'GEMINI_API_KEY' in str(exc_info.value)

    def test_lmstudio_without_api_key_ok(self):
        """LM Studio provider works without GEMINI_API_KEY."""
        from kanka_wiki_updater.core.config import load_config

        env = {**self._BASE, 'LLM_PROVIDER': 'lmstudio'}
        cfg = load_config(env)
        assert cfg.llm_provider == 'lmstudio'


class TestLogUsage:
    """Token-usage logging: must be informative and never break a call."""

    def test_openai_usage_format(self, capsys):
        _log_usage('strata', 'm1', {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30}, 'stop')
        err = capsys.readouterr().err
        assert '[llm] provider=strata model=m1' in err
        assert 'prompt_tokens=10' in err
        assert 'completion_tokens=20' in err
        assert 'total_tokens=30' in err
        assert 'finish_reason=stop' in err

    def test_gemini_usage_metadata_format(self, capsys):
        _log_usage('gemini', 'g1', {'promptTokenCount': 5, 'candidatesTokenCount': 7, 'totalTokenCount': 12}, 'STOP')
        err = capsys.readouterr().err
        assert 'prompt_tokens=5' in err
        assert 'completion_tokens=7' in err
        assert 'finish_reason=STOP' in err

    def test_missing_usage_does_not_raise(self, capsys):
        _log_usage('lmstudio', 'm', None, None)
        err = capsys.readouterr().err
        assert 'prompt_tokens=?' in err
        assert 'completion_tokens=?' in err
        assert 'finish_reason=unknown' in err
