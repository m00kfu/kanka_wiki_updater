# Plan: Distinguish auth failures from connection errors in Strata model discovery

## Context

While regenerating a proposal in the web review UI, the user got:

> Could not reach the Strata server at http://127.0.0.1:47831/v1 to discover the model ID.

The real cause was a **stale web-server process** (started days earlier) holding
old Strata credentials; the server answered `GET /v1/models` with **401**, but
`_resolve_strata_model()` in `kanka_wiki_updater/llm/providers.py` catches every
`requests.exceptions.RequestException` — including the `HTTPError` raised by
`resp.raise_for_status()` — and re-raises it as "Could not reach the Strata
server". Auth failures, 5xx, and genuine connection problems all look identical,
which sent the user debugging the wrong thing.

The user's immediate fix is restarting the web server (they'll do it themselves).
This plan covers the error-message improvement so the next occurrence is
self-diagnosing.

## Approach

In `_resolve_strata_model()`, split the exception handling:

- `requests.exceptions.ConnectionError` / `Timeout` → keep the existing
  "Could not reach the Strata server" message (unchanged).
- `requests.exceptions.HTTPError` (from `raise_for_status()`) → new message:
  - 401/403: point at `STRATA_API_KEY` (wrong/missing key, or server restarted
    with a different key — e.g. a stale web process after a `.env` edit).
  - other statuses: report the status code and URL generically.

Keep it to one function; no new helpers, no retry logic.

## Files to modify

1. **`kanka_wiki_updater/llm/providers.py`** — `_resolve_strata_model()`
   (currently ~line 270–300): replace the single
   `except requests.exceptions.RequestException` block with:
   ```python
   except requests.exceptions.HTTPError as e:
       status = e.response.status_code if e.response is not None else None
       if status in (401, 403):
           raise LLMError(
               f'The Strata server at {config.STRATA_BASE_URL} rejected the API key '
               f'({status}) while listing models. Check STRATA_API_KEY in .env — if the '
               'server was restarted with a different key, or the web app was started '
               'before the last .env edit, restart it so it reloads the key.'
           ) from e
       raise LLMError(
           f'The Strata server at {config.STRATA_BASE_URL} returned HTTP {status} '
           'while listing models.'
       ) from e
   except requests.exceptions.RequestException as e:
       raise LLMError(... existing 'Could not reach' message unchanged ...) from e
   ```

2. **`tests/test_llm/test_providers.py`** — in `TestStrataChat`, add two tests
   next to `test_strata_chat_autodetect_unreachable_server`:
   - discovery returns 401 → `LLMError` matching `STRATA_API_KEY`;
   - discovery returns 500 → `LLMError` matching `HTTP 500`.
   Style: mock `requests.get` to return a `MagicMock` response whose
   `raise_for_status` side-effect raises `requests.exceptions.HTTPError` with a
   fake response attached (or set `status_code` + call real
   `raise_for_status` via a small fake).

## Reuse

- Existing 401 handling pattern in `strata_chat()` (`status_msgs={401: ...}`) —
  same operator-facing phrasing style ("set STRATA_API_KEY in your .env").
- Existing test fixtures in `TestStrataChat` (config isolation, `_strata_model_cache.clear()`).

## Steps

- [x] 1. Split exception handling in `_resolve_strata_model()` (HTTPError vs connection errors)
- [x] 2. Add 401 and 500 discovery-error tests
- [x] 3. `ruff check . --fix && ruff format . && pytest`

## Verification

- `pytest tests/test_llm/test_providers.py -v`
- Manual: temporarily point `STRATA_BASE_URL` at a keyed server with a bogus key
  (or `openssl`-style fake) and confirm the new 401 message; a dead port still
  shows the old "Could not reach" message.

## Out of scope

- Retrying discovery, caching negative results, or changing when
  `STRATA_MODEL` auto-detection runs.
- Restarting the user's web server (user handles it).