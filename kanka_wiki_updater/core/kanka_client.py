"""Thin HTTP wrapper around the Kanka API v1 using requests.Session."""

import threading
import time as _time
from email.utils import parsedate_to_datetime as _parsed

import requests

from . import config
from .debug import make_debug

# Module-wide shared token bucket: every KankaClient in the process throttles
# against the same bucket, so concurrent callers (Flask request threads, the
# sync orchestrator thread, CLI runs) draw from one budget instead of each
# racing its own clock. Guarded by _throttle_lock.
# Refill rate = 1/KANKA_REQUEST_INTERVAL tokens per second, capped at
# KANKA_BURST_TOKENS; each request consumes one token. Idle time banks up to
# capacity tokens, so batch operations (reverts, approvals) can burst before
# settling to the interval spacing. Capacity 1 == the old fixed start-to-start
# pacing exactly.
_bucket_tokens: float | None = None  # starts full on first use
_bucket_last_ts: float | None = None
_throttle_lock = threading.Lock()


_debug = make_debug('KANKA')


class KankaError(RuntimeError):
    """Raised when a Kanka operation fails (backward-compatible alias).

    ``status_code`` carries the HTTP status for API-status failures (401,
    403, 404, other >= 400, exhausted 429s) so callers can distinguish,
    e.g. a missing resource (404) from an auth failure. ``None`` for
    non-HTTP failures (connection errors, retry-logic bugs).
    """

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


# Maps accepted entity ``kind`` values to their Kanka API endpoint segment.
# Both American and British spellings of "organization" are accepted so callers
# can't trip over the method-name (American) vs path-name (British) split.
# Singular forms are accepted too — proposals and queue entries carry singular
# kinds ('character'), API paths are plural ('characters').
_ENTRY_KINDS = {
    'character': 'characters',
    'characters': 'characters',
    'location': 'locations',
    'locations': 'locations',
    'organization': 'organisations',
    'organizations': 'organisations',
    'organisations': 'organisations',
    'creature': 'creatures',
    'creatures': 'creatures',
}

# Response fields kept from create-entity responses (dropping Kanka's other
# payload fields so callers get a stable, minimal shape).
_RESPONSE_KEYS = ('id', 'entity_id', 'name', 'entry')

# Kanka relation visibility level used for all tool-created relations.
_DEFAULT_RELATION_VISIBILITY_ID = 1


def _entry_to_html(text):
    """Convert plain-text entry content to Kanka's HTML line-break format."""
    return text.replace('\n\n', '<br><br>').replace('\n', '<br>')


def endpoint_for_kind(kind):
    """Return the Kanka API endpoint segment for an entity kind.

    Accepts singular ('character') or plural ('characters') spellings, and
    American or British forms of "organization". Raises KankaError for unknown
    kinds: silently defaulting to another kind could PATCH the wrong entity
    (each type has its own id space) or mask data loss in revert/reset paths.

    Single home for the kind→endpoint mapping; call sites used to carry their
    own duplicate copies (or build method names with f-strings).
    """
    endpoint = _ENTRY_KINDS.get(kind)
    if endpoint is None:
        raise KankaError(f'Unknown entity kind: {kind!r}')
    return endpoint


class KankaClient:
    # Fallback for instances built via __new__ without __init__ (some unit
    # tests do this): no proactive pacing. __init__ overrides from config.
    _request_interval = 0.0
    _burst_capacity = 0.0

    def __init__(self):

        self._base_url = config.KANKA_BASE_URL.rstrip('/')
        self._campaign_id = int(config.KANKA_CAMPAIGN_ID)
        self._retry_on_rate_limit = True
        # Minimum seconds between request starts (proactive pacing); <= 0 disables.
        self._request_interval = float(config.KANKA_REQUEST_INTERVAL)
        # Token-bucket capacity: how much idle-refilled burst capacity to bank.
        # Values <= 0 clamp to 1 (pure fixed pacing, no bursting).
        self._burst_capacity = max(1.0, float(config.KANKA_BURST_TOKENS))

        self._session = requests.Session()
        self._session.headers.update(
            {
                'Authorization': f'Bearer {config.KANKA_TOKEN}',
                'Accept': 'application/json',
                'Content-Type': 'application/json',
            }
        )

    def _throttle(self):
        """Enforce proactive request pacing (token bucket) before a request.

        The module-wide shared bucket refills at ``1/self._request_interval``
        tokens per second, capped at ``self._burst_capacity``. Each request
        consumes one token; when the bucket is empty the caller sleeps until
        a token accrues. The whole accounting (and the sleep) happens while
        holding ``_throttle_lock``, so concurrent callers queue up and share
        one budget -- the rate-budget behavior Kanka's ~30 req/min limit
        wants. Idle time banks up to capacity tokens, so a batch (revert,
        approval) fires back-to-back before settling to the interval spacing.

        A dry wait sleeps exactly the deficit, and the sleep happens under
        the lock, so no refill can interleave: afterwards the bucket holds
        exactly one token, ready to be consumed -- no debt carried, no
        double-charge. Capacity 1 reproduces the old fixed start-to-start
        pacing exactly. Intervals <= 0 disable pacing entirely (reactive
        429 handling only).
        """
        global _bucket_tokens, _bucket_last_ts
        interval = self._request_interval
        capacity = self._burst_capacity
        if interval <= 0 or capacity <= 0:
            return
        with _throttle_lock:
            now = _time.monotonic()
            if _bucket_tokens is None:
                # First use ever: start with a full bucket.
                _bucket_tokens = capacity
                _bucket_last_ts = now
            else:
                _bucket_tokens = min(capacity, _bucket_tokens + (now - _bucket_last_ts) / interval)
            if _bucket_tokens < 1.0:
                _time.sleep((1.0 - _bucket_tokens) * interval)
                # The sleep accrued exactly the deficit (nothing could refill
                # in between: we hold the lock), so the bucket holds one token.
                _bucket_tokens = 1.0
            _bucket_last_ts = _time.monotonic()
            _bucket_tokens -= 1.0

    def _request(self, method: str, endpoint: str, *, follow_pages: bool = False, **kwargs) -> dict:
        """Make HTTP request to Kanka API with automatic retry on rate limits.

        ``endpoint`` is a path segment relative to the campaign root, or a
        full URL (used internally when following ``links.next``). With
        ``follow_pages=True`` (paginated GET list endpoints), pages are
        fetched until ``links.next`` is exhausted and their ``data`` arrays
        merged; every page rides the same retry/status handling below, so a
        rate-limited or failed page raises instead of silently truncating.
        """
        url = endpoint if endpoint.startswith('http') else f'{self._base_url}/campaigns/{self._campaign_id}/{endpoint}'
        # Pace every HTTP attempt -- including each page of a paginated fetch,
        # which are separate attempts -- except 429 retries: the server's
        # Retry-After already paces those, and double-pacing would stretch
        # recovery delays.
        skip_throttle = False
        attempts = 0
        delay = 1.0
        max_delay = 15.0
        max_retries = 8
        merged_items = None
        merged = None

        while attempts <= max_retries:
            if not skip_throttle:
                self._throttle()
            skip_throttle = False
            try:
                response = self._session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                raise KankaError(f'Request failed: {exc}') from exc

            if response.status_code == 429:
                attempts += 1
                if not self._retry_on_rate_limit or attempts > max_retries:
                    raise KankaError('Rate limit exceeded after retries', status_code=429)
                retry_after = response.headers.get('Retry-After')
                if retry_after:
                    try:
                        delay = float(retry_after)
                    except ValueError:
                        try:
                            delta = _parsed(retry_after) - _parsed(response.headers.get('Date', ''))
                            delay = max(0, delta.total_seconds())
                        except (ValueError, TypeError):
                            delay *= 2
                else:
                    remaining = response.headers.get('X-RateLimit-Remaining')
                    reset = response.headers.get('X-RateLimit-Reset')
                    if remaining and reset:
                        try:
                            if int(remaining) == 0:
                                delay = max(0, int(reset) - _time.time())
                        except (ValueError, TypeError):
                            pass
                    else:
                        delay *= 2
                delay = min(delay, max_delay)
                _time.sleep(delay)
                skip_throttle = True  # next iteration is a server-paced retry
                continue

            if response.status_code == 401:
                raise KankaError('Invalid authentication token', status_code=401)
            elif response.status_code == 403:
                raise KankaError('Access forbidden', status_code=403)
            elif response.status_code == 404:
                raise KankaError(f'Resource not found: {endpoint}', status_code=404)
            elif response.status_code >= 400:
                msg = response.text or f'HTTP {response.status_code}'
                raise KankaError(f'API error {response.status_code}: {msg}', status_code=response.status_code)

            if method == 'DELETE':
                return {}
            result = response.json()
            if not follow_pages or not isinstance(result, dict):
                return result

            # follow_pages: merge this page's data, then follow links.next.
            if merged_items is None:
                merged_items = []
                merged = dict(result)
            merged_items.extend(result.get('data') or [])
            next_url = (result.get('links') or {}).get('next')
            if not next_url:
                merged['data'] = merged_items
                return merged
            url = next_url
            kwargs.pop('params', None)  # next URLs are self-contained
            attempts = 0  # each page gets its own retry budget

        # Defensive safety net: unreachable today (every loop path returns or
        # raises), kept so a future edit to the retry loop can't silently
        # fall through and return None from a `-> dict` function.
        raise KankaError('Unexpected error in request retry logic')

    # -- Journals (session notes) ---------------------------------------

    def get_journals(self, since=None, journal_types=None):
        """Fetch journals, optionally filtered by type(s).

        Kanka's API does not support multiple ``type`` values in a single
        request (repeated query params are silently deduplicated), so when
        several types are requested we issue one call per type and merge the
        results.
        """
        if journal_types:
            all_journals = []
            for jtype in journal_types:
                params = {}
                if since:
                    params['last_sync'] = since
                params['type'] = jtype
                resp = self._request('GET', 'journals', params=params)
                all_journals.extend(resp.get('data') or [])
            return all_journals
        # No type filter — single call is fine.
        params = {}
        if since:
            params['last_sync'] = since
        resp = self._request('GET', 'journals', params=params)
        return resp.get('data') or []

    def get_journal(self, journal_id):
        """Fetch a single journal by its ID.

        Uses the Kanka ``GET 1.0/journals/{id}`` endpoint directly,
        which is more reliable than filtering the list endpoint.
        Returns ``None`` when the journal does not exist (404). Other
        KankaErrors (auth failures, server errors) propagate so callers
        can distinguish "missing journal" from "couldn't check".
        """
        try:
            resp = self._request('GET', f'journals/{journal_id}')
        except KankaError as exc:
            if exc.status_code == 404:
                return None  # journal does not exist
            raise
        data = resp.get('data') if isinstance(resp, dict) else {}
        # The single-journal endpoint returns the journal object directly,
        # not wrapped in a list.
        if isinstance(data, list):
            return data[0] if data else None
        return data or None

    # -- Characters / Locations ------------------------------------------

    def _get_all_pages(self, endpoint, page_size=50, extra_params=None):
        """Fetch all pages of results from a paginated Kanka API endpoint.

        Pagination is handled by ``_request(follow_pages=True)``, which follows
        `links.next` with full retry/status semantics — a rate-limited or failed
        page raises instead of silently truncating the result list.
        Returns a combined list of all items across every page.
        """
        params = {'related': True}
        if extra_params:
            params.update(extra_params)
        params['page[size]'] = page_size
        resp = self._request('GET', endpoint, params=params, follow_pages=True)
        return resp.get('data') or []

    def get_characters(self):
        return self._get_all_pages('characters') or []

    def get_locations(self):
        return self._get_all_pages('locations') or []

    def get_organizations(self):
        return self._get_all_pages('organisations') or []

    def get_creatures(self):
        return self._get_all_pages('creatures') or []

    def fetch_by_kind(self, kind):
        """Fetch every entity of one kind, regardless of spelling variant.

        Single dispatch point replacing call sites that built method names
        with f-strings (``getattr(client, f'get_{kind}s')``), which only
        worked by luck of naming: the get_* methods use American plurals
        while the API paths use British ('organisations').
        """
        fetchers = {
            'characters': self.get_characters,
            'locations': self.get_locations,
            'organisations': self.get_organizations,
            'creatures': self.get_creatures,
        }
        return fetchers[endpoint_for_kind(kind)]()

    def update_entity_entry(self, kind, entity_local_id, entry_text):
        """kind is 'characters', 'locations', 'organisations' (American spellings also
        accepted), or 'creatures'; entity_local_id is the type-specific `id` field
        (NOT `entity_id`).

        Raises KankaError on an unknown kind: silently doing nothing would mask
        data loss in the revert/reset paths, and defaulting to another kind
        could PATCH the wrong entity (each type has its own id space).
        """
        endpoint = endpoint_for_kind(kind)
        self._request('PATCH', f'{endpoint}/{entity_local_id}', json={'entry': _entry_to_html(entry_text)})

    def _create_entity(self, endpoint, name, entry=None, **extra):
        """Shared implementation for the per-type create_* methods."""
        data = {'name': name}
        if entry:
            data['entry'] = _entry_to_html(entry)
        data.update(extra)
        resp = self._request('POST', endpoint, json=data)
        resp_data = resp.get('data') or {}
        return {'data': {k: resp_data.get(k) for k in _RESPONSE_KEYS}}

    def _delete_entity(self, endpoint, local_id):
        """Shared implementation for the per-type delete_* methods."""
        self._request('DELETE', f'{endpoint}/{local_id}')
        return True

    def create_character(self, name, entry=None, **extra):
        """Create a new character. `name` is the only required field."""
        return self._create_entity('characters', name, entry, **extra)

    def create_location(self, name, entry=None, **extra):
        """Create a new location. `name` is the only required field."""
        return self._create_entity('locations', name, entry, **extra)

    def delete_entity(self, kind, local_id):
        """Delete an entity of any kind, resolving the endpoint via
        :func:`endpoint_for_kind` (singular/plural and AmE/BrE spellings).

        Raises KankaError for unknown kinds.  Single home for kind→delete
        resolution; callers used to carry their own kind→method maps.
        """
        return self._delete_entity(endpoint_for_kind(kind), local_id)

    def delete_character(self, local_id):
        return self.delete_entity('character', local_id)

    def delete_location(self, local_id):
        return self.delete_entity('location', local_id)

    def create_creature(self, name, entry=None, **extra):
        """Create a new creature. `name` is the only required field."""
        return self._create_entity('creatures', name, entry, **extra)

    def delete_creature(self, local_id):
        return self.delete_entity('creature', local_id)

    def create_organization(self, name, entry=None, **extra):
        """Create a new organisation. `name` is the only required field."""
        return self._create_entity('organisations', name, entry, **extra)

    def delete_organization(self, local_id):
        return self.delete_entity('organization', local_id)

    # -- Relations --------------------------------------------------------

    def get_relations(self, entity_id):
        _debug(f'get_relations(entity_id={entity_id})')
        resp = self._request('GET', f'entities/{entity_id}/relations')
        data = resp.get('data') or []
        if isinstance(data, dict):
            data = [data]
        _debug(f'  -> {len(data)} relations returned')
        return data

    def create_relation(
        self,
        entity_id,
        target_id,
        relation,
        attitude=None,
        two_way=False,
        visibility_id=_DEFAULT_RELATION_VISIBILITY_ID,
    ):
        _debug(
            f'create_relation(entity_id={entity_id}, target_id={target_id}, relation={relation!r}, '
            f'attitude={attitude!r}, two_way={two_way}, visibility_id={visibility_id})'
        )
        body = {
            'owner_id': entity_id,
            'target_id': target_id,
            'relation': relation,
            'visibility_id': visibility_id,
        }
        if attitude is not None:
            body['attitude'] = attitude
        if two_way:
            body['two_way'] = True
        resp = self._request('POST', f'entities/{entity_id}/relations', json=body)
        data = resp.get('data') or {}
        if isinstance(data, list):
            data = data[0] if data else {}
        result = {'data': {k: data.get(k) for k in ['id', 'owner_id', 'target_id', 'relation']}}
        _debug(f'  -> {result}')
        return result

    def update_relation(self, entity_id, relation_id, **fields):
        _debug(f'update_relation(entity_id={entity_id}, relation_id={relation_id}, {fields})')
        self._request('PATCH', f'entities/{entity_id}/relations/{relation_id}', json=fields)
        _debug('  -> succeeded')

    def delete_relation(self, entity_id, relation_id):
        _debug(f'delete_relation(entity_id={entity_id}, relation_id={relation_id})')
        self._request('DELETE', f'entities/{entity_id}/relations/{relation_id}')
        _debug('  -> succeeded')
        return True
