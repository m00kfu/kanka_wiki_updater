# Merge LM Studio & Strata settings into one local OpenAI-compatible provider

## Context

`LMSTUDIO_*` and `STRATA_*` env settings both configure local OpenAI-compatible
servers, and the transport code has already converged: `lmstudio_chat()` and
`strata_chat()` in `kanka_wiki_updater/llm/providers.py` are thin wrappers over
the shared `_openai_chat()` helper. Remaining differences are only: default URL
(port 1234 vs 8080), model resolution (Strata auto-detects via `GET
/v1/models`; LM Studio sends a dummy `local-model`), optional Bearer auth
(Strata only), and provider-specific error strings.

**Goal:** collapse both into a single `local` provider with one settings group
(`LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`), one chat implementation, and
real model auto-detection for every local server.

## Decisions (confirmed with user)

1. **Full merge** — one provider id `local`; `lmstudio_chat` + `strata_chat`
   collapse into a single `local_chat`.
2. **Naming** — `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` (matches the
   existing `LLM_` prefix for shared tuning settings).
3. **Hard break** — `LMSTUDIO_*` / `STRATA_*` env vars are ignored entirely;
   no fallback, no deprecation shim. Users update `.env`.
4. **Model default** — empty `LLM_MODEL` = auto-detect via `GET /v1/models`
   (generalize Strata's discovery; it works for any OpenAI-compatible server,
   including LM Studio).

Additional detail decided during planning (flag if unwanted): a legacy
`LLM_PROVIDER=lmstudio|strata` value raises a clear `ValueError` at config
load ("merged into `local`") instead of silently falling back — otherwise a
stale `.env` would quietly connect to the default localhost:1234 while the
user thinks they're pointing at their old server.

## Approach

### `kanka_wiki_updater/core/config.py`

- `Config` dataclass: drop `lmstudio_base_url`, `lmstudio_model`,
  `strata_base_url`, `strata_model`, `strata_api_key`; add:
  - `llm_base_url: str = 'http://localhost:1234/v1'` (LM Studio port kept as
    the default since `local` replaces the old default provider)
  - `llm_model: str = ''` (empty = auto-detect)
  - `llm_api_key: str = ''`
- `load_config()`: read the three new vars; default `llm_provider` becomes
  `'local'`; validation raises `ValueError` for `LLM_PROVIDER` in
  `{'lmstudio', 'strata'}` with a "merged into local" message.
- Compat layer: remove `LMSTUDIO_*` / `STRATA_*` module constants, add
  `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`.
- Update gemini/opencode missing-key error strings that say
  "set LLM_PROVIDER=lmstudio" → `local`; refresh docstrings/comments that
  name LM Studio/Strata individually (llm_temperature, llm_thinking_level).
- `active_max_tokens()` unchanged (only branches on gemini).

### `kanka_wiki_updater/llm/providers.py`

- Delete `lmstudio_chat`, `strata_chat`, `_strata_headers`,
  `_resolve_strata_model`, `_strata_model_cache`.
- Add `local_chat(system_prompt, user_prompt, temperature=None, max_tokens=None)`
  built on `_openai_chat()` with:
  - `url=f'{config.LLM_BASE_URL}/chat/completions'`
  - model from `_resolve_local_model()` (renamed generalization of
    `_resolve_strata_model`: uses `LLM_MODEL` when set, else `GET
    {LLM_BASE_URL}/models`, prefers `status.value == 'loaded'`, cached in
    `_local_model_cache` keyed by base URL)
  - Bearer header only when `LLM_API_KEY` set (`_local_headers()`)
  - generic operator-facing messages: "local OpenAI-compatible server at
    {url}", hints referencing `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`;
    keep the 401 status hint (server started with `--api-key`)
- `_PROVIDER_FUNCS = {'local': local_chat, 'opencode': opencode_chat, 'gemini': gemini_chat}`;
  `chat_json()` unknown-provider fallback becomes `'local'`.

### `.env.example`

Replace the two setting blocks with one:

```
# LLM provider selection ("local", "opencode", or "gemini")
# LLM_PROVIDER=local

# Local OpenAI-compatible server (LM Studio, Strata, llama.cpp, ...)
# LLM_BASE_URL=http://localhost:1234/v1   # API endpoint, ending in /v1
# LLM_MODEL=                              # empty = auto-detect loaded model (GET /v1/models)
# LLM_API_KEY=                            # only if the server was started with an API key
```

Also fix the surrounding comments (line ~40 "shared by LM Studio / Strata /
OpenCode Zen", the `provider=strata` log example, the thinking-level comment).

### Docs

- `README.md:41,43,105-106` — replace `LMSTUDIO_MODEL` / Strata instructions
  with the `local` provider + `LLM_*` vars.
- `AGENTS.md:79,129,156` — providers.py description and the LLM-providers
  gotcha bullet.

## Files to modify

- `kanka_wiki_updater/core/config.py`
- `kanka_wiki_updater/llm/providers.py`
- `.env.example`
- `README.md`, `AGENTS.md`
- `tests/test_core/test_config.py` (`test_lmstudio_base_url_defaults`,
  `test_lmstudio_ok_without_keys` → local variants; add legacy-provider-id
  error test)
- `tests/test_llm/test_providers.py` (merge `TestLmStudioChat` +
  `TestStrataChat` into `TestLocalChat`; imports at :14-15; dispatcher tests
  at :612-641; `test_lmstudio_without_api_key_ok` at :724; `_log_usage` tests
  at :737-753 use provider names as free strings — update labels)
- `tests/test_sync/test_proposal_constants.py:77` (monkeypatches
  `LLM_PROVIDER='lmstudio'` → `'local'`)

## Reuse

- `_openai_chat()` (providers.py:151) — unchanged shared POST/parse flow.
- `_resolve_strata_model()` logic (providers.py:296) — generalize as-is,
  including the per-base-URL cache pattern (providers.py:285).
- `_strata_headers()` (providers.py:288) — generalize to `LLM_API_KEY`.

## Steps

- [x] Run GitNexus `impact` on `load_config`, `chat_json`, `lmstudio_chat`,
      `strata_chat` (AGENTS.md requirement) before editing.
- [x] Rewrite config fields + `load_config()` + compat constants in
      `core/config.py`.
- [x] Merge provider wrappers in `llm/providers.py` (`local_chat`,
      `_resolve_local_model`, `_local_headers`, `_local_model_cache`).
- [x] Update `.env.example`, `README.md`, `AGENTS.md`.
- [x] Update the three test files; add coverage for: auto-detect, Bearer auth,
      401 hints, legacy-provider-id `ValueError`, new defaults.
- [x] `ruff format .` + `ruff check .`.

## Verification

- `pytest` (full suite) — especially `tests/test_llm/test_providers.py` and
  `tests/test_core/test_config.py`.
- `ruff check .` clean.
- Manual: update local `.env` to the new vars; run one sync against LM Studio
  with empty `LLM_MODEL` (confirm auto-detection logs the real model id) and
  with an explicit model; confirm connection-error message names the right
  base URL. Optionally repeat against a Strata server with `LLM_API_KEY` set.
- Confirm `LLM_PROVIDER=strata` in `.env` now fails fast with the merge hint.