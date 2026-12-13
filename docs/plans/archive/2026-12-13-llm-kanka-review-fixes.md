# Plan: LLM docstring/`__all__` cleanup + `KankaClient` create/delete dedup

## Context

Code review surfaced two items:

1. **Stale docstrings + leaky re-export in `llm/`**
   - `kanka_wiki_updater/llm/client.py:4-5` — docstring references `llm_providers.py` and `.llm_client`, names that don't exist (pre-rename). The module is `llm/providers.py`; callers import from `llm.client`.
   - `kanka_wiki_updater/llm/providers.py:6` — docstring says `llm_client.py re-exports chat_json()`; should say `llm/client.py`.
   - `kanka_wiki_updater/llm/client.py:9-15` — re-exports private `_extract_json` in the import list and `__all__`. Verified by grep: no production or test code imports `_extract_json` (or `JSON_BLOCK_RE`) via `llm.client` — tests import both directly from `llm.providers` (`tests/test_llm/test_providers.py:8-15`); the only external consumer of `llm.client` is `sync/synopsis_generator.py:45` (`LLMError, chat_json`) plus one test importing `LLMError` (`tests/test_sync/test_relation_parsing.py:354`). So `_extract_json` can be dropped from `client.py` entirely. `JSON_BLOCK_RE` is likewise unused via `client` but is a public-looking name; keep it re-exported to stay conservative (only the flagged private `_extract_json` is removed).

2. **Copy-paste in `core/kanka_client.py:273-330`** — 8 near-identical methods: `create_character/location/creature/organization` repeat the same body (build `data` dict, HTML-ify `entry`, `**extra` update, POST, shape response to `['id','entity_id','name','entry']` — the shaping is copy-pasted 4×), and `delete_character/location/creature/organization` repeat the same DELETE + `return True`. `update_entity_entry` (`core/kanka_client.py:264`) also duplicates the `entry.replace(...)` HTML conversion. Public method names must stay — `cli/revert.py:338-341` dispatches by name (`'character': 'delete_character'`, …), `sync_engine` and tests call/mock them by name (`tests/test_core/test_kanka_client.py:167-210`, `tests/test_cli/test_revert.py:214-291`, `tests/test_review/test_review_web.py`).

## Approach

**LLM module (item 1):**
- Rewrite `client.py` docstring: logic lives in `providers.py`; this module is a backward-compat re-export layer.
- Rewrite `providers.py` docstring line: `llm_client.py` → `llm/client.py`.
- Remove `_extract_json` from `client.py`'s import list and `__all__`.

**KankaClient (item 2):** extract two private helpers + one module-level function:

```python
_RESPONSE_KEYS = ('id', 'entity_id', 'name', 'entry')

def _entry_to_html(text):
    return text.replace('\n\n', '<br><br>').replace('\n', '<br>')
```

Inside the class:

```python
def _create_entity(self, endpoint, name, entry=None, **extra):
    data = {'name': name}
    if entry:
        data['entry'] = _entry_to_html(entry)
    data.update(extra)
    resp = self._request('POST', endpoint, json=data)
    resp_data = resp.get('data') or {}
    return {'data': {k: resp_data.get(k) for k in _RESPONSE_KEYS}}

def _delete_entity(self, endpoint, local_id):
    self._request('DELETE', f'{endpoint}/{local_id}')
    return True
```

The 8 public methods become one-line delegations, keeping their existing docstrings and signatures:

```python
def create_character(self, name, entry=None, **extra):
    """Create a new character. `name` is the only required field."""
    return self._create_entity('characters', name, entry, **extra)
# … same pattern: locations→'locations', creatures→'creatures', organizations→'organisations'
def delete_character(self, local_id):
    return self._delete_entity('characters', local_id)
```

Note the American-method/British-path mapping: `create_organization`/`delete_organization` use `'organisations'` (matches `_ENTRY_KINDS` in `core/kanka_client.py:33-41` and the existing copy-pasted bodies).

`update_entity_entry` switches its inline HTML conversion to `_entry_to_html(entry_text)` (same behavior).

## Files to modify

- `kanka_wiki_updater/llm/client.py` — docstring + drop `_extract_json` re-export
- `kanka_wiki_updater/llm/providers.py` — one docstring line
- `kanka_wiki_updater/core/kanka_client.py` — helpers + 8 delegating methods + `update_entity_entry` reuse

No test changes needed — public API is unchanged; the existing suite exercises every touched method directly (`tests/test_core/test_kanka_client.py:167-210` covers create/delete character/location with entry shaping assertions, `tests/test_cli/test_revert.py:214-291` covers all four delete names).

## Reuse

- `_entry_to_html` consolidates the conversion currently inline at `core/kanka_client.py:264` (`update_entity_entry`) and 4× in the create methods.
- `_ENTRY_KINDS` map (`core/kanka_client.py:33-41`) stays as-is for `update_entity_entry`; wrappers hardcode endpoint strings (same as today's bodies).
- Existing test suite is the verification harness.

## Steps

- [x] 1. `llm/client.py`: fix docstring (providers.py / llm.client names); remove `_extract_json` from imports and `__all__`.
- [x] 2. `llm/providers.py`: fix `llm_client.py` → `llm/client.py` in module docstring.
- [x] 3. `core/kanka_client.py`: add `_entry_to_html` + `_RESPONSE_KEYS`; add `_create_entity`/`_delete_entity`; rewrite the 8 public methods as delegations; use `_entry_to_html` in `update_entity_entry`.
- [x] 4. Run `ruff check .` + `ruff format .`, then `pytest` (full suite).

## Verification

- `ruff check .` + `ruff format --check .` — clean.
- `pytest -q` — full suite green (650 passed / 17 skipped baseline).
- `python3 -c "from kanka_wiki_updater.llm.client import LLMError, chat_json, JSON_BLOCK_RE; import kanka_wiki_updater.cli.revert"` — imports OK; `python3 -c "from kanka_wiki_updater.llm.client import _extract_json"` should now fail (expected).