# Plan: Consolidate the three OpenAI-compatible chat functions

> **Date:** 2026-12-12
> **Status:** ready for review
> **Source:** maintainability audit §1.1 H1 (`.docs/maintainability-audit-2026-12-12.md`),
> plus adjacent micro-fixes H2/H3/H4 from the same file (flagged below, easy to drop).

## Context

`kanka_wiki_updater/llm/providers.py:168-408` contains three copy-pasted
OpenAI-compatible chat functions — `lmstudio_chat`, `strata_chat`, `opencode_chat` —
that duplicate the same POST → parse → log-usage → empty-content-handling →
`_extract_json` flow (~40 lines each). Only URLs, headers, model resolution, and
error wording differ. The duplication has already drifted:

- `strata_chat` catches `ConnectionError` (:307); `lmstudio_chat` doesn't — a
  connection failure there raises a raw `requests.exceptions.ConnectionError`
  instead of an operator-actionable `LLMError`.
- `opencode_chat` handles 401/429; `lmstudio_chat` has no status handling at all.
- The empty-content / token-limit / reasoning-model messages are near-identical
  with only the provider name and trailing hint swapped.

Also in scope (same file, flagged, trivially droppable):

- **H2:** `chat_json` (:487-509) resolves temperature/max-tokens defaults four
  times with `0.2` hardcoded in three branches *and* in every wrapper signature —
  two sources of truth for the default temperature.
- **H3:** `_TRUNCATION_END_PATTERNS` (:33-42) is dead code — zero references;
  `_looks_truncated` re-implements it inline with different literals.
- **H4:** `gemini_chat` logs `finish_reason_raw` (:479) instead of the mapped
  `finish_reason`, so the documented `finish_reason=length` token-sizing workflow
  (config.py:56-63) breaks for Gemini.

Outcome: one shared `_openai_chat()` helper carrying the flow once, per-provider
wording kept local, all existing error messages preserved verbatim, public API
unchanged. Gemini stays separate (genuinely different request/response shape).

## Approach

### 1. Shared helper `_openai_chat(...)`

```python
def _openai_chat(provider_name, system_prompt, user_prompt, *,
                 url, headers=None, model, temperature, max_tokens,
                 timeout_msg, connection_msg=None, status_msgs=None,
                 length_hint, reasoning_hint):
```

Flow (single copy):

1. Build kwargs conditionally, then POST:
   ```python
   post_kwargs = {}
   if headers is not None:
       post_kwargs['headers'] = headers
   resp = requests.post(url, json={...}, timeout=config.LLM_TIMEOUT_SECONDS, **post_kwargs)
   ```
   — **`url` must stay the first positional arg** (dispatcher test asserts
   `mock_post.call_args.args[0]`), **`headers` passed as kwarg only when not
   None** (strata test asserts `call_args.kwargs['headers']`; lmstudio currently
   passes no headers kwarg and must keep doing so).
2. `Timeout` → `LLMError(timeout_msg)`.
3. `ConnectionError` → `LLMError(connection_msg)` when `connection_msg` given.
4. Status checks via `status_msgs` dict, e.g. `{401: 'Strata rejected the API key...'}`
   → `LLMError(msg)`; then `resp.raise_for_status()`.
5. Parse `choices[0]`, `_log_usage(provider_name, model, usage, finish_reason)`.
6. Empty content: `finish_reason == 'length'` → token-limit message ending in
   `length_hint`; else `reasoning_content` present → thinking message ending in
   `reasoning_hint`; else generic empty-content message.
7. `return _extract_json(content, finish_reason=finish_reason)`.

### 2. Thin wrappers (same public signatures)

`lmstudio_chat` / `strata_chat` / `opencode_chat` keep
`(system_prompt, user_prompt, temperature=0.2, max_tokens=None)` and become
~12-line builders of the message strings + one `_openai_chat(...)` call:

- lmstudio: `url=f'{config.LMSTUDIO_BASE_URL}/chat/completions'`, no headers,
  `model=config.LMSTUDIO_MODEL`, **new** `connection_msg` (drift fix), no
  status_msgs.
- strata: `url=f'{config.STRATA_BASE_URL}/chat/completions'`,
  `headers=_strata_headers()` (always a dict, even empty — matches current),
  `model=_resolve_strata_model()`, `status_msgs={401: ...}`.
- opencode: fixed URL, Bearer header, `model=config.OPENCODE_MODEL`,
  `status_msgs={401: ..., 429: ...}`, pre-check `OPENCODE_API_KEY` stays.

All provider-specific message text moves into the wrappers verbatim (the audit
praised the operator-actionable tone — nothing gets genericized).

### 3. `chat_json` single resolution + dispatch table (H2)

```python
_PROVIDER_FUNCS = {'lmstudio': lmstudio_chat, 'strata': strata_chat,
                   'opencode': opencode_chat, 'gemini': gemini_chat}

def chat_json(system_prompt, user_prompt, temperature=None, max_tokens=None):
    provider = config.LLM_PROVIDER if config.LLM_PROVIDER in _PROVIDER_FUNCS else 'lmstudio'
    if temperature is None:
        temperature = (config.GEMINI_TEMPERATURE if provider == 'gemini'
                       else config.LLM_TEMPERATURE)
    if max_tokens is None:
        max_tokens = (config.GEMINI_MAX_TOKENS if provider == 'gemini'
                      else config.LLM_MAX_TOKENS)
    return _PROVIDER_FUNCS[provider](system_prompt, user_prompt, temperature, max_tokens)
```

Unknown provider still falls back to lmstudio (current `else` behavior).

### 4. Config + micro-fixes

- `core/config.py`: add `LLM_TEMPERATURE = float(os.environ.get('LLM_TEMPERATURE', '0.2'))`
  next to the other LLM settings (import-time parse like its neighbors; no new
  validation semantics — lazy config validation is a separate plan).
- H3: delete `_TRUNCATION_END_PATTERNS` (no test or code references it).
- H4: `gemini_chat` — `_log_usage(..., finish_reason)` (mapped) instead of
  `finish_reason_raw`.

## Files to modify

- `kanka_wiki_updater/llm/providers.py` — helper + wrappers + dispatch + H3/H4.
- `kanka_wiki_updater/core/config.py` — `LLM_TEMPERATURE`.
- `tests/test_llm/test_providers.py` — new tests (below); existing tests must
  pass unchanged.

## Reuse

- `_log_usage`, `_extract_json`, `_looks_truncated` — unchanged, reused as-is.
- `_strata_headers()`, `_resolve_strata_model()`, `_strata_model_cache` — unchanged
  (tests clear the cache; keep it module-level).
- `llm/client.py` re-exports (`JSON_BLOCK_RE`, `LLMError`, `_extract_json`,
  `chat_json`) — untouched.
- No production caller imports the wrappers directly — only `chat_json` (via
  `llm/client.py`) is used by `sync/ingest_journal.py` and
  `sync/synopsis_generator.py`; tests call the wrappers directly, so their
  signatures are the compatibility contract.

## Compatibility contract (must hold)

- `requests.post(url, ...)` positional URL; `headers` kwarg only when provided.
- Wrapper signatures unchanged; `strata_chat('system', 'user')` etc. work with
  defaults.
- Error messages preserved verbatim (tests match on
  `'STRATA_API_KEY'`, `'Could not connect to the Strata server'`).
- `LLMError`, `_extract_json`, `JSON_BLOCK_RE`, `_strata_model_cache` stay
  importable from `kanka_wiki_updater.llm.providers`.

## Steps

- [x] 1. Add `_openai_chat` helper to providers.py (flow above).
- [x] 2. Rewrite `lmstudio_chat`, `strata_chat`, `opencode_chat` as thin wrappers
      over it, preserving every message string; add lmstudio `connection_msg`.
- [x] 3. Replace `chat_json` branch chain with `_PROVIDER_FUNCS` dispatch +
      single default resolution.
- [x] 4. Add `LLM_TEMPERATURE` to config.py; H3 delete dead constant; H4 log
      mapped finish_reason in gemini_chat.
- [x] 5. Tests: lmstudio ConnectionError → `LLMError` (match 'Could not connect
      to LM Studio'); `chat_json` honors `LLM_TEMPERATURE` (monkeypatch config,
      assert `mock_post.call_args.kwargs['json']['temperature']`); assert
      gemini usage log prints `finish_reason=length` for MAX_TOKENS (capsys).
- [x] 6. `ruff check . && ruff format --check` (fix if needed) + full `pytest`.

## Verification

- `pytest tests/test_llm/ -v` — all existing provider/dispatcher/config/log tests
  pass unmodified, plus the three new tests.
- Full `pytest` — no regressions in sync/review suites (they mock `chat_json`,
  unaffected).
- `ruff check .` clean.
- Manual smoke (if LM Studio/Strata running): one synopsis generation against a
  local provider; confirm `[llm] provider=... finish_reason=...` stderr line and
  a proposal lands in the queue.