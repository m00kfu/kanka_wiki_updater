# kanka_client H5 + H6: fail-loud entity kinds & pagination

## Context

From the maintainability audit (`.docs/maintainability-audit-2026-12-12.md`, §1 core/llm report):

**H5 — `core/kanka_client.py:203-214` `update_entity_entry` silently no-ops on unknown `kind`.**
The if/elif chain covers `characters`/`locations`/`organisations`/`creatures` with no `else` —
an unknown kind returns without doing anything and without an error. Two call sites mask this
further by defaulting unknown kinds to `'characters'`:

- `cli/revert.py:306-315` — `_KIND_MAP.get(entry['entity_kind'], 'characters')`
- `sync/sync_engine.py:331-339` — `kind_map.get(proposal['entity_kind'], 'characters')`

Since each entity type has its own `id` space, defaulting to `characters` can PATCH the *wrong
entity* (id collision) or 404 — a silent data-loss path in revert/reset. `cli/reset_to_first.py:104-112`
already does it right: skip + warn on unknown kind.

Naming trap: client methods use American `create_organization`/`delete_organization`/`get_organizations`
while API paths use British `organisations`.

**H6 — `core/kanka_client.py:148-189` `_get_all_pages` re-implements HTTP logic and degrades it.**
It bypasses `_request` entirely: flat 3 s sleep on 429 (ignores `Retry-After`), only 3 retries then
`break` → **silent truncation** (partial entity lists propagate into mention resolution with no
error), and no 401/403/404/5xx mapping. `_request` (lines 42-97) already has all of this done well
(exponential backoff, Retry-After/X-RateLimit headers, 8 retries, raise on exhaustion, status mapping).

## Approach

### H5 — kind→endpoint dict + raise on unknown

- Module-level dict in `kanka_client.py` (user approved: accept both spellings):
  `_ENTRY_KINDS = {'characters': 'characters', 'locations': 'locations', 'organization': 'organisations', 'organizations': 'organisations', 'organisations': 'organisations', 'creatures': 'creatures'}`
  (singular forms stay the callers' business).
- `update_entity_entry`: look up the dict; unknown kind → `raise KankaError(f'Unknown entity kind: {kind!r}')`. All four branches collapse to one `_request('PATCH', f'{endpoint}/{entity_local_id}', ...)`.
- **Callers (user approved: fix both):**
  - `cli/revert.py`: replace `.get(..., 'characters')` with skip + yellow warning (match `reset_to_first.py` pattern).
  - `sync/sync_engine.py`: replace `.get(..., 'characters')` with append-to-`errors` + skip the update.
  - (`sync_engine.py:301-309` new-entity path: `getattr(client, f'create_{entity_type}')` already fails loud via AttributeError on unknown type; its `kind_param` default is near-dead — leave as-is.)

### H6 — `_request` follows `links.next`

- Add keyword param `follow_pages: bool = False` to `_request`. On success with `follow_pages=True`:
  merge `data` arrays while `links.next` exists, requesting each next URL (absolute — allow
  `_request` to accept a full URL in place of an endpoint, e.g. `endpoint.startswith('http')`),
  without re-sending params (next URLs are self-contained; current code does the same via `params.clear()`).
  Return the merged `{'data': [...], ...}` dict — `_request` keeps its "return parsed JSON" contract.
- All existing 429/status handling then applies per page; retry exhaustion raises instead of truncating.
- `_get_all_pages` collapses to: build `params = {'related': True, **(extra_params or {}), 'page[size]': page_size}` → `_request('GET', endpoint, params=params, follow_pages=True)` → return `resp.get('data') or []`. Its four callers (`get_characters/locations/organizations/creatures`) are untouched.

## Files to modify

- `kanka_wiki_updater/core/kanka_client.py` — both fixes
- `kanka_wiki_updater/cli/revert.py` — unknown-kind skip (if approved)
- `kanka_wiki_updater/sync/sync_engine.py` — unknown-kind error+skip (if approved)
- `tests/test_core/test_kanka_client.py` — new tests (see Verification)
- possibly `tests/test_cli/test_revert.py`, `tests/test_sync/test_sync_engine.py` — if caller behavior changes

## Reuse

- `_request` retry/backoff/status-mapping loop (`kanka_client.py:42-97`) — H6 makes pagination ride on it.
- `reset_to_first.py:_kind_map()` + skip-with-warning pattern (`reset_to_first.py:104-112`) — template for revert.py.
- Existing test scaffolding: `tests/test_core/test_kanka_client.py` `_make_mock_session` / `KankaClient.__new__` pattern (455-line file, 30+ tests already mock the session).

## Steps

- [x] 1. H5: `_ENTRY_KINDS` dict + `update_entity_entry` raise-on-unknown; collapse branches.
- [x] 2. H5 callers: revert.py skip+warn; sync_engine.py errors+skip.
- [x] 3. H6: `follow_pages` in `_request` (absolute-URL support + data merge).
- [x] 4. H6: `_get_all_pages` thin wrapper.
- [x] 5. Tests: unknown kind raises; both org spellings; multi-page merge; 429 Retry-After mid-pagination; retry exhaustion raises (no truncation); 401 mapping during pagination.
- [ ] 6. `ruff check . && ruff format .` + full `pytest`; GitNexus `impact` before edits, `detect_changes` before commit.

## Verification

- `pytest tests/test_core/test_kanka_client.py -v` then full suite.
- Manual (optional, needs live Kanka): sync one campaign with >50 entities of some type to confirm pagination completeness; revert a batch to confirm no behavior change for known kinds.

## Decisions (user-confirmed)

1. **Scope: client + callers** — fix `update_entity_entry` raise AND both `.get(..., 'characters')` defaults (revert.py skip+warn, sync_engine.py errors+skip).
2. **Spelling: accept both** — dict maps `organization`/`organizations`/`organisations` → `organisations` endpoint.