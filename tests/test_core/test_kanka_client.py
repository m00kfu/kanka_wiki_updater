"""Tests for KankaClient HTTP wrapper (raw requests.Session)."""

from unittest.mock import MagicMock, patch

import pytest

from kanka_wiki_updater.core import config as config_mod
from kanka_wiki_updater.core import kanka_client as kanka_client_mod
from kanka_wiki_updater.core.kanka_client import KankaClient, KankaError, endpoint_for_kind

# -- helpers -----------------------------------------------------------------


def _make_mock_session():
    """Build a mock requests.Session for unit tests."""
    return MagicMock()


@pytest.fixture(autouse=True)
def _no_proactive_pacing(monkeypatch):
    """Default every test to no proactive pacing.

    Throttling uses a module-shared token bucket and a positive default
    interval (2.1s); without this reset, multi-request tests (pagination,
    429 retries) would sleep for real. Throttle tests override
    ``_request_interval`` explicitly where needed.
    """
    monkeypatch.setattr(kanka_client_mod, '_bucket_tokens', None)
    monkeypatch.setattr(kanka_client_mod, '_bucket_last_ts', None)
    monkeypatch.setattr(config_mod, 'KANKA_REQUEST_INTERVAL', 0)


class _FakeClock:
    """Deterministic replacement for the ``_time`` module: monotonic clock
    that sleep() advances, plus a ``sleeps`` log."""

    def __init__(self, start: float = 100.0):
        self.t = start
        self.sleeps: list[float] = []

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds

    def time(self):
        return self.t


# -- tests -------------------------------------------------------------------


class TestKankaError:
    def test_is_runtime_error_subclass(self):
        assert issubclass(KankaError, RuntimeError)

    def test_contains_message(self):
        err = KankaError('bad thing')
        assert 'bad thing' in str(err)

    def test_status_code_defaults_to_none(self):
        assert KankaError('bad thing').status_code is None

    def test_status_code_carried(self):
        assert KankaError('missing', 404).status_code == 404


class TestGetJournalErrorHandling:
    """get_journal swallows only 404; auth/server errors propagate."""

    def _make_client(self):
        client = KankaClient.__new__(KankaClient)
        client._session = MagicMock()
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True
        return client

    def test_404_returns_none(self):
        client = self._make_client()
        client._request = MagicMock(side_effect=KankaError('Resource not found: journals/5', status_code=404))
        assert client.get_journal(5) is None

    def test_auth_error_propagates(self):
        client = self._make_client()
        client._request = MagicMock(side_effect=KankaError('Invalid authentication token', status_code=401))
        with pytest.raises(KankaError, match='Invalid authentication'):
            client.get_journal(5)

    def test_server_error_propagates(self):
        client = self._make_client()
        client._request = MagicMock(side_effect=KankaError('API error 500: boom', status_code=500))
        with pytest.raises(KankaError, match='API error 500'):
            client.get_journal(5)

    def test_request_attaches_status_code_on_404(self):
        client = self._make_client()
        resp = MagicMock()
        resp.status_code = 404
        resp.text = ''
        client._session.request.return_value = resp
        with pytest.raises(KankaError) as exc_info:
            client._request('GET', 'journals/5')
        assert exc_info.value.status_code == 404


class TestRequestErrors:
    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_400_raises_kanka_error(self, mock_session_cls):
        session = _make_mock_session()
        resp = MagicMock()
        resp.status_code = 400
        resp.text = 'Bad Request'
        session.request.return_value = resp

        client = KankaClient.__new__(KankaClient)
        client._session = session
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True

        with pytest.raises(KankaError, match='400'):
            client._request('GET', 'journals')


class TestGetAllPagination:
    def test_single_page(self):
        session = _make_mock_session()
        resp_data = [{'id': 1, 'name': 'Journal 1'}, {'id': 2, 'name': 'Journal 2'}]
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'data': resp_data}
        session.request.return_value = mock_resp

        client = KankaClient.__new__(KankaClient)
        client._session = session
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True

        result = client.get_journals(since='2024-01-01', journal_types=['Session'])
        assert len(result) == 2
        assert result[0]['id'] == 1


class TestCRUDOperations:
    def _make_session(self, return_value=None):
        session = _make_mock_session()
        resp = MagicMock()
        resp.status_code = 200
        if return_value is not None:
            resp.json.return_value = return_value
        else:
            resp.json.return_value = {'data': []}
        session.request.return_value = resp
        return session

    def _make_client(self, return_value=None):
        session = self._make_session(return_value)
        client = KankaClient.__new__(KankaClient)
        client._session = session
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True
        return client, session

    # -- journals --

    def test_get_journals_passes_params(self):
        client, session = self._make_client()
        resp_data = {'data': [{'id': 1, 'name': 'Test'}]}
        session.request.return_value.json.return_value = resp_data
        client.get_journals(since='2024-01-01', journal_types=['Session'])
        call_kwargs = session.request.call_args[1]
        assert 'params' in call_kwargs
        assert call_kwargs['params']['last_sync'] == '2024-01-01'
        # Single type → one call with string value
        assert call_kwargs['params']['type'] == 'Session'

    def test_get_journals_passes_multiple_types(self):
        client, session = self._make_client()
        resp_data = {'data': [{'id': 1, 'name': 'Test'}]}
        session.request.return_value.json.return_value = resp_data
        client.get_journals(since='2024-01-01', journal_types=['Session', 'Draft'])
        # Multiple types → two separate calls, one per type
        assert session.request.call_count == 2
        call_args_1 = session.request.call_args_list[0]
        call_args_2 = session.request.call_args_list[1]
        assert call_args_1[1]['params']['type'] == 'Session'
        assert call_args_2[1]['params']['type'] == 'Draft'

    def test_get_journals_no_filter_when_empty_list(self):
        client, session = self._make_client()
        resp_data = {'data': [{'id': 1, 'name': 'Test'}]}
        session.request.return_value.json.return_value = resp_data
        client.get_journals(since='2024-01-01', journal_types=[])
        # Empty list → no type filter, single call without type param
        call_kwargs = session.request.call_args[1]
        assert 'type' not in call_kwargs['params']

    # -- update entity entry --

    def test_update_entity_entry_converts_newlines(self):
        client, session = self._make_client()
        client.update_entity_entry('characters', 123, 'para1\n\npara2\nline3')
        call_kwargs = session.request.call_args[1]
        assert call_kwargs['json']['entry'] == 'para1<br><br>para2<br>line3'

    # -- create character --

    def test_create_character_with_entry(self):
        client, session = self._make_client()
        resp_data = {'data': {'id': 1, 'entity_id': 42, 'name': 'Alice', 'entry': 'A warrior.'}}
        session.request.return_value.json.return_value = resp_data

        result = client.create_character('Alice', entry='A brave warrior.')
        call_kwargs = session.request.call_args[1]
        assert call_kwargs['json']['name'] == 'Alice'
        assert call_kwargs['json']['entry'] == 'A brave warrior.'
        assert result['data']['name'] == 'Alice'

    def test_create_character_without_entry(self):
        client, session = self._make_client()
        resp_data = {'data': {'id': 2, 'entity_id': 43, 'name': 'Bob', 'entry': None}}
        session.request.return_value.json.return_value = resp_data

        client.create_character('Bob')
        call_kwargs = session.request.call_args[1]
        assert 'entry' not in call_kwargs['json']

    # -- create location --

    def test_create_location_with_entry(self):
        client, session = self._make_client()
        resp_data = {'data': {'id': 3, 'entity_id': 44, 'name': 'Waterdeep', 'entry': 'A city.'}}
        session.request.return_value.json.return_value = resp_data

        client.create_location('Waterdeep', entry='A coastal city.')
        call_kwargs = session.request.call_args[1]
        assert call_kwargs['json']['name'] == 'Waterdeep'

    # -- delete --

    def test_delete_character(self):
        client, session = self._make_client()
        result = client.delete_character(456)
        call_args = session.request.call_args
        assert call_args[0][0] == 'DELETE'
        assert '/characters/456' in call_args[0][1]
        assert result is True

    def test_delete_location(self):
        client, session = self._make_client()
        result = client.delete_location(789)
        call_args = session.request.call_args
        assert call_args[0][0] == 'DELETE'
        assert '/locations/789' in call_args[0][1]
        assert result is True

    def test_delete_entity_resolves_kind(self):
        client, session = self._make_client()
        result = client.delete_entity('character', 321)
        call_args = session.request.call_args
        assert call_args[0][0] == 'DELETE'
        assert '/characters/321' in call_args[0][1]
        assert result is True

    def test_delete_entity_unknown_kind_raises(self):
        client, session = self._make_client()
        with pytest.raises(KankaError, match='Unknown entity kind'):
            client.delete_entity('villain', 123)
        session.request.assert_not_called()

    # -- relations --

    def test_create_relation_with_attitude(self):
        client, session = self._make_client()
        resp_data = {'data': [{'id': 1, 'owner_id': 123, 'target_id': 456, 'relation': 'Sworn enemy'}]}
        session.request.return_value.json.return_value = resp_data

        client.create_relation(123, 456, 'Sworn enemy', attitude=-80)
        call_args = session.request.call_args
        assert call_args[0][0] == 'POST'
        assert '/entities/123/relations' in call_args[0][1]
        body = call_args[1]['json']
        assert body['owner_id'] == 123
        assert body['target_id'] == 456
        assert body['relation'] == 'Sworn enemy'
        assert body['attitude'] == -80
        assert body['visibility_id'] == 1

    def test_create_relation_without_attitude(self):
        client, session = self._make_client()
        resp_data = {'data': [{'id': 2, 'owner_id': 123, 'target_id': 456, 'relation': 'Friend'}]}
        session.request.return_value.json.return_value = resp_data

        client.create_relation(123, 456, 'Friend', attitude=None)
        call_kwargs = session.request.call_args[1]
        body = call_kwargs['json']
        assert 'attitude' not in body

    def test_create_relation_with_two_way(self):
        client, session = self._make_client()
        resp_data = {'data': [{'id': 3, 'owner_id': 123, 'target_id': 456, 'relation': 'Friend'}]}
        session.request.return_value.json.return_value = resp_data

        client.create_relation(123, 456, 'Friend', two_way=True)
        call_kwargs = session.request.call_args[1]
        body = call_kwargs['json']
        assert body['two_way'] is True

    def test_update_relation(self):
        client, session = self._make_client()
        client.update_relation(123, 999, relation='Enemy', attitude=-50)
        call_args = session.request.call_args
        assert call_args[0][0] == 'PATCH'
        assert '/entities/123/relations/999' in call_args[0][1]
        call_kwargs = session.request.call_args[1]
        assert call_kwargs['json'] == {'relation': 'Enemy', 'attitude': -50}

    def test_delete_relation(self):
        client, session = self._make_client()
        client.delete_relation(123, 999)
        call_args = session.request.call_args
        assert call_args[0][0] == 'DELETE'
        assert '/entities/123/relations/999' in call_args[0][1]


# -- sanity: ensure KankaClient can be instantiated with mocked env -----------


class TestInstantiation:
    def test_can_create_client(self):
        """KankaClient() should not raise when token is set."""
        client = KankaClient()
        assert client._session is not None  # requests.Session instance

    def test_session_has_correct_headers(self):

        client = KankaClient()
        headers = dict(client._session.headers)
        assert 'Authorization' in headers or any('authorization' in k.lower() for k in headers)
        assert 'Accept' in headers or any('accept' in k.lower() for k in headers)


class TestRequestRetry:
    """Test the _request method's retry and error handling."""

    def _make_mock_response(self, status_code=200, response_body=None, headers=None):
        mock_resp = MagicMock()
        mock_resp.status_code = status_code
        mock_resp.headers = headers or {}
        if response_body is not None:
            mock_resp.json.return_value = response_body
        else:
            mock_resp.json.return_value = {'data': []}
        return mock_resp

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_200_returns_json(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(200, {'data': [1, 2]})
        client._session.request.return_value = mock_resp

        result = client._request('GET', 'journals')
        assert result == {'data': [1, 2]}

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_401_raises_kanka_error(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(401)
        client._session.request.return_value = mock_resp

        with pytest.raises(KankaError, match='Invalid authentication'):
            client._request('GET', 'journals')

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_delete_returns_empty_dict(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(204, None)
        mock_resp.json.side_effect = ValueError('No JSON')
        client._session.request.return_value = mock_resp

        result = client._request('DELETE', 'characters/123')
        assert result == {}

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_403_raises_kanka_error(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(403)
        client._session.request.return_value = mock_resp

        with pytest.raises(KankaError, match='Access forbidden'):
            client._request('GET', 'journals')

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_404_raises_kanka_error(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(404)
        client._session.request.return_value = mock_resp

        with pytest.raises(KankaError, match='Resource not found'):
            client._request('GET', 'journals')

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_500_raises_kanka_error(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(500, {'error': 'Internal error'})
        client._session.request.return_value = mock_resp

        with pytest.raises(KankaError, match='API error 500'):
            client._request('GET', 'journals')

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_rate_limit_retries_then_succeeds(self, mock_session_cls):

        with patch('kanka_wiki_updater.core.kanka_client._time') as mock_time:
            client = KankaClient.__new__(KankaClient)
            client._base_url = 'https://api.kanka.io/1.0'
            client._campaign_id = 999
            client._retry_on_rate_limit = True
            client._session = MagicMock()

            # First call returns 429, second succeeds
            rate_limited_resp = self._make_mock_response(429)
            success_resp = self._make_mock_response(200, {'data': [1]})
            client._session.request.side_effect = [rate_limited_resp, success_resp]

            result = client._request('GET', 'journals')
            assert result == {'data': [1]}
            assert client._session.request.call_count == 2
            mock_time.sleep.assert_called()

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_rate_limit_respects_retry_after_header(self, mock_session_cls):

        with patch('kanka_wiki_updater.core.kanka_client._time') as mock_time:
            client = KankaClient.__new__(KankaClient)
            client._base_url = 'https://api.kanka.io/1.0'
            client._campaign_id = 999
            client._retry_on_rate_limit = True
            client._session = MagicMock()

            rate_limited_resp = self._make_mock_response(429)
            rate_limited_resp.headers['Retry-After'] = '0.1'
            success_resp = self._make_mock_response(200, {'data': []})
            client._session.request.side_effect = [rate_limited_resp, success_resp]

            result = client._request('GET', 'journals')
            assert result == {'data': []}
            mock_time.sleep.assert_called_with(0.1)

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_rate_limit_exhausted_raises(self, mock_session_cls):

        with patch('kanka_wiki_updater.core.kanka_client._time') as mock_time:
            client = KankaClient.__new__(KankaClient)
            client._base_url = 'https://api.kanka.io/1.0'
            client._campaign_id = 999
            client._retry_on_rate_limit = True
            client._session = MagicMock()

            rate_limited_resp = self._make_mock_response(429)
            # Return 429 for all attempts (max_retries=8, so we need 9 total calls)
            client._session.request.side_effect = [rate_limited_resp] * 10

            with pytest.raises(KankaError, match='Rate limit exceeded'):
                client._request('GET', 'journals')
            assert mock_time.sleep.call_count >= 2  # At least a few retries happened

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_429_disabled_does_not_retry(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = False
        client._session = MagicMock()

        rate_limited_resp = self._make_mock_response(429)
        client._session.request.return_value = rate_limited_resp

        with pytest.raises(KankaError, match='Rate limit exceeded'):
            client._request('GET', 'journals')

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_request_exception_raises_kanka_error(self, mock_session_cls):
        import requests as _requests

        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 999
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        client._session.request.side_effect = _requests.RequestException('connection refused')

        with pytest.raises(KankaError, match='Request failed'):
            client._request('GET', 'journals')

    def test_init_creates_session_with_correct_headers(self):

        client = KankaClient()
        assert hasattr(client, '_session')
        assert hasattr(client, '_base_url')
        assert hasattr(client, '_campaign_id')
        assert hasattr(client, '_retry_on_rate_limit')
        # Verify session has correct headers set
        hdrs_lower = {k.lower(): k for k in client._session.headers}
        assert 'authorization' in hdrs_lower or any('authorization' in k for k in client._session.headers)
        assert 'accept' in hdrs_lower or any('accept' in k for k in client._session.headers)

    @patch('kanka_wiki_updater.core.kanka_client.requests.Session')
    def test_url_construction_includes_campaign_id(self, mock_session_cls):
        client = KankaClient.__new__(KankaClient)
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 42
        client._retry_on_rate_limit = True
        client._session = MagicMock()
        mock_resp = self._make_mock_response(200, {'data': []})
        client._session.request.return_value = mock_resp

        client._request('GET', 'journals')
        called_url = client._session.request.call_args[0][1]
        assert '/campaigns/42/' in called_url


class TestUpdateEntityEntryKinds:
    """H5: update_entity_entry must fail loud on unknown kinds and map
    both American and British spellings of 'organization'."""

    def _make_client(self):
        session = MagicMock()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'data': {}}
        session.request.return_value = resp
        client = KankaClient.__new__(KankaClient)
        client._session = session
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True
        return client, session

    @pytest.mark.parametrize(
        'kind,endpoint',
        [
            ('characters', 'characters'),
            ('locations', 'locations'),
            ('organisations', 'organisations'),
            ('organization', 'organisations'),
            ('organizations', 'organisations'),
            ('creatures', 'creatures'),
        ],
    )
    def test_known_kinds_map_to_endpoints(self, kind, endpoint):
        client, session = self._make_client()
        client.update_entity_entry(kind, 123, 'hello')
        called_url = session.request.call_args[0][1]
        assert called_url.endswith(f'{endpoint}/123')
        assert session.request.call_args[0][0] == 'PATCH'

    def test_unknown_kind_raises_without_requesting(self):
        client, session = self._make_client()
        with pytest.raises(KankaError, match='Unknown entity kind'):
            client.update_entity_entry('items', 123, 'hello')
        session.request.assert_not_called()


class TestEndpointForKind:
    """L6: single kind→endpoint map shared by every call site — singular and
    plural spellings, American and British forms of 'organization'."""

    @pytest.mark.parametrize(
        'kind,endpoint',
        [
            ('character', 'characters'),
            ('characters', 'characters'),
            ('location', 'locations'),
            ('locations', 'locations'),
            ('creature', 'creatures'),
            ('creatures', 'creatures'),
            ('organization', 'organisations'),  # AmE method-name spelling
            ('organizations', 'organisations'),
            ('organisations', 'organisations'),  # BrE API-path spelling
        ],
    )
    def test_maps_singular_plural_and_ame_bre(self, kind, endpoint):
        assert endpoint_for_kind(kind) == endpoint

    def test_unknown_kind_raises(self):
        with pytest.raises(KankaError, match='Unknown entity kind'):
            endpoint_for_kind('villain')


class TestFetchByKind:
    """L6: fetch_by_kind dispatches without f-string method-name surgery."""

    def _make_client(self):
        client = KankaClient.__new__(KankaClient)
        for name in ('get_characters', 'get_locations', 'get_organizations', 'get_creatures'):
            setattr(client, name, MagicMock(return_value=[{'id': 1}]))
        return client

    @pytest.mark.parametrize(
        'kind,method',
        [
            ('character', 'get_characters'),
            ('location', 'get_locations'),
            ('organization', 'get_organizations'),
            ('organisations', 'get_organizations'),
            ('creature', 'get_creatures'),
        ],
    )
    def test_dispatches_to_right_getter(self, kind, method):
        client = self._make_client()
        result = client.fetch_by_kind(kind)
        getattr(client, method).assert_called_once_with()
        assert result == [{'id': 1}]

    def test_unknown_kind_raises_before_fetching(self):
        client = self._make_client()
        with pytest.raises(KankaError, match='Unknown entity kind'):
            client.fetch_by_kind('dragon')
        client.get_characters.assert_not_called()


class TestPaginationFollowsNext:
    """H6: _get_all_pages rides _request's retry/status handling via
    follow_pages — no silent truncation, no duplicated HTTP logic."""

    def _make_mock_response(self, status_code=200, response_body=None, headers=None):
        mock_resp = MagicMock()
        mock_resp.status_code = status_code
        mock_resp.headers = headers or {}
        mock_resp.json.return_value = response_body if response_body is not None else {}
        mock_resp.text = ''
        return mock_resp

    def _make_client(self):
        client = KankaClient.__new__(KankaClient)
        client._session = MagicMock()
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True
        return client

    def test_multi_page_merge(self):
        client = self._make_client()
        next_url = 'https://api.kanka.io/1.0/campaigns/1/characters?page=2'
        page1 = self._make_mock_response(200, {'data': [{'id': 1}, {'id': 2}], 'links': {'next': next_url}})
        page2 = self._make_mock_response(200, {'data': [{'id': 3}], 'links': {}})
        client._session.request.side_effect = [page1, page2]

        result = client.get_characters()
        assert [item['id'] for item in result] == [1, 2, 3]
        assert client._session.request.call_count == 2
        # Second request uses the absolute next URL and drops query params.
        second = client._session.request.call_args_list[1]
        assert second[0][1] == next_url
        assert 'params' not in second[1]

    def test_single_page_no_links(self):
        client = self._make_client()
        page = self._make_mock_response(200, {'data': [{'id': 1}], 'links': {}})
        client._session.request.side_effect = [page]
        assert client.get_characters() == [{'id': 1}]
        assert client._session.request.call_count == 1

    def test_429_mid_pagination_respects_retry_after(self):
        client = self._make_client()
        next_url = 'https://api.kanka.io/1.0/campaigns/1/characters?page=2'
        rate_limited = self._make_mock_response(429, headers={'Retry-After': '0.5'})
        page1 = self._make_mock_response(200, {'data': [{'id': 1}], 'links': {'next': next_url}})
        page2 = self._make_mock_response(200, {'data': [{'id': 2}], 'links': {}})
        client._session.request.side_effect = [rate_limited, page1, page2]

        with patch('kanka_wiki_updater.core.kanka_client._time') as mock_time:
            result = client.get_characters()
        assert [item['id'] for item in result] == [1, 2]
        mock_time.sleep.assert_called_with(0.5)

    def test_pagination_retry_exhaustion_raises_no_truncation(self):
        client = self._make_client()
        rate_limited = self._make_mock_response(429)
        client._session.request.side_effect = [rate_limited] * 20

        with (
            patch('kanka_wiki_updater.core.kanka_client._time'),
            pytest.raises(KankaError, match='Rate limit exceeded'),
        ):
            client.get_characters()

    def test_401_mid_pagination_raises(self):
        client = self._make_client()
        next_url = 'https://api.kanka.io/1.0/campaigns/1/characters?page=2'
        page1 = self._make_mock_response(200, {'data': [{'id': 1}], 'links': {'next': next_url}})
        forbidden = self._make_mock_response(401)
        client._session.request.side_effect = [page1, forbidden]

        with pytest.raises(KankaError, match='Invalid authentication token'):
            client.get_characters()


class TestRequestThrottling:
    """Proactive pacing via the module-wide shared token bucket.

    Capacity 1 reproduces the old fixed start-to-start pacing exactly, so
    the existing tests (all built with capacity=1) double as regression
    coverage for that behavior.
    """

    def _make_client(self, interval: float, capacity: float = 1.0):
        client = KankaClient.__new__(KankaClient)
        client._session = _make_mock_session()
        client._base_url = 'https://api.kanka.io/1.0'
        client._campaign_id = 1
        client._retry_on_rate_limit = True
        client._request_interval = interval
        client._burst_capacity = capacity
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'data': []}
        client._session.request.return_value = resp
        return client

    def test_paces_consecutive_requests(self):
        """First request is free; each subsequent one waits out the interval."""
        client = self._make_client(2.1)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client._request('GET', 'journals')
            client._request('GET', 'journals')
            client._request('GET', 'journals')
        assert clock.sleeps == [2.1, 2.1]

    def test_interval_read_from_config_at_init(self, monkeypatch):
        monkeypatch.setattr(config_mod, 'KANKA_REQUEST_INTERVAL', 1.5)
        assert KankaClient()._request_interval == 1.5

    @pytest.mark.parametrize('interval', [0, -1])
    def test_non_positive_interval_disables_pacing(self, interval):
        client = self._make_client(interval)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for _ in range(3):
                client._request('GET', 'journals')
        assert clock.sleeps == []

    def test_clock_is_shared_across_instances(self):
        """Two clients (as produced by the 12 per-operation construction
        sites) throttle against each other, not just their own clock."""
        client_a = self._make_client(2.1)
        client_b = self._make_client(2.1)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client_a._request('GET', 'journals')  # stamps the shared clock
            client_b._request('GET', 'journals')  # fresh instance, still paced
        assert clock.sleeps == [2.1]

    def test_elapsed_time_shortens_next_wait(self):
        """Pacing is start-to-start: time already elapsed since the last
        request reduces (or eliminates) the next sleep."""
        client = self._make_client(2.1)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client._request('GET', 'journals')  # stamps t=100
            clock.t += 1.0  # other work happens for a second
            client._request('GET', 'journals')  # only 1.1s left to wait
        assert clock.sleeps == [1.1]

    def test_pagination_paces_each_page(self):
        """Pages of one paginated fetch are separate HTTP attempts: every
        page after the first is paced, not fired back-to-back."""
        client = self._make_client(2.1)
        page1 = MagicMock()
        page1.status_code = 200
        page1.json.return_value = {
            'data': [{'id': 1}],
            'links': {'next': 'https://api.kanka.io/1.0/campaigns/1/characters?page=2'},
        }
        page2 = MagicMock()
        page2.status_code = 200
        page2.json.return_value = {'data': [{'id': 2}], 'links': {}}
        client._session.request.side_effect = [page1, page2]
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client.get_characters()
        assert client._session.request.call_count == 2
        assert clock.sleeps == [2.1]  # first page free, second page paced

    def test_429_retry_is_not_additionally_paced(self):
        """A retry after 429 rides the server's Retry-After only; the pacing
        interval must not stretch it further."""
        client = self._make_client(2.1)
        rate_limited = MagicMock()
        rate_limited.status_code = 429
        rate_limited.headers = {'Retry-After': '0.5'}
        ok = MagicMock()
        ok.status_code = 200
        ok.json.return_value = {'data': []}
        client._session.request.side_effect = [rate_limited, ok]
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client.get_characters()
        assert clock.sleeps == [0.5]

    # -- token bucket (burst capacity) --------------------------------

    def test_burst_through_capacity(self):
        """Capacity N lets the first N requests (bucket starts full) fire
        back-to-back; the N+1th waits one interval for a token to accrue."""
        client = self._make_client(2.1, capacity=5)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for _ in range(5):
                client.get_characters()
        assert clock.sleeps == []  # all five rode the initial full bucket
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client.get_characters()
        assert clock.sleeps == [2.1]

    def test_idle_refill_banks_tokens(self):
        """Idle time refills the bucket up to capacity: burn it, idle a full
        refill period, then burst the banked tokens without any sleep."""
        client = self._make_client(2.1, capacity=5)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for _ in range(5):
                client.get_characters()  # initial full bucket, no sleeps
        assert clock.sleeps == []
        assert kanka_client_mod._bucket_tokens == pytest.approx(0.0)
        clock.t += 10.5  # 5 tokens' worth of idle refill
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for _ in range(5):
                client.get_characters()
        assert clock.sleeps == []  # burst rode the banked tokens
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client.get_characters()
        assert clock.sleeps == [2.1]  # bucket dry again

    def test_refill_capped_at_capacity(self):
        """Long idle does not bank unboundedly: refill stops at capacity."""
        client = self._make_client(2.1, capacity=3)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for _ in range(3):
                client.get_characters()
        assert clock.sleeps == []
        clock.t += 1000.0  # far more than enough idle time to refill
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for _ in range(3):
                client.get_characters()
        assert clock.sleeps == []  # exactly capacity tokens banked, no more
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client.get_characters()
        assert clock.sleeps == [2.1]

    def test_dry_wait_sleeps_exact_deficit(self):
        """A dry-bucket waiter sleeps exactly the deficit; the following
        request then waits the plain interval again -- the deficit was fully
        absorbed by the sleep, not charged twice."""
        client = self._make_client(2.1, capacity=1)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            client.get_characters()  # token available: free
            client.get_characters()  # sleeps 2.1
            client.get_characters()  # no elapsed time: sleeps 2.1 again
        assert clock.sleeps == [2.1, 2.1]

    def test_bucket_shared_across_instances_at_capacity(self):
        """Concurrent clients draw from one bucket: capacity N total across
        instances, not N per instance."""
        a = self._make_client(2.1, capacity=4)
        b = self._make_client(2.1, capacity=4)
        clock = _FakeClock()
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            for client in (a, b):
                for _ in range(2):
                    client.get_characters()
        assert clock.sleeps == []  # 4 requests total == capacity, still free
        with patch('kanka_wiki_updater.core.kanka_client._time', clock):
            a.get_characters()
        assert clock.sleeps == [2.1]
