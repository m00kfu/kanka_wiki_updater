# Plan: `LLM_THINKING_LEVEL` .env setting for LLM reasoning effort

## Context

Users running reasoning/"thinking" models currently have no way to control how
much thinking the model does — the only mitigations documented today are
raising `LLM_MAX_TOKENS` or disabling thinking in the provider's own settings
(see the `length_hint`/`reasoning_hint` strings in `llm/providers.py`). This
adds a single `.env` setting, `LLM_THINKING_LEVEL`, that controls the model's
thinking/reasoning effort at request time.

Decisions confirmed with the user (m00015):

- **Name:** `LLM_THINKING_LEVEL` (matches the `LLM_*` prefix convention).
- **Unset = skip:** no thinking parameter is sent at all (provider default).
- **Invalid value = fail fast:** config load raises a clear `ValueError`
  listing the valid options (same style as `_parse_int`'s error).
- **Gemini exempt:** Gemini keeps its own `GEMINI_*` settings (temperature,
  max_tokens); `LLM_THINKING_LEVEL` does not apply to it, mirroring how
  `LLM_TEMPERATURE`/`LLM_MAX_TOKENS` are already exempt.
- **Accepted values:** `off`, `minimal`, `low`, `medium`, `high`
  (case-insensitive).

## Approach

Store the raw level string in `Config` (empty string = unset). Each
OpenAI-compatible provider wrapper translates the level into its wire format:

| Level | `reasoning_effort` param (LM Studio / Strata / OpenCode Zen) |
|-------|--------------------------------------------------------------|
| `off` | omitted |
| `minimal` / `low` / `medium` / `high` | passed through verbatim |

`off` is simply "send nothing", which matches the provider default for local
servers — no special-casing beyond skipping the param. If a server rejects an
effort value it doesn't support (e.g. an older llama.cpp server), the existing
error path surfaces the HTTP error; no new retry logic.

## Files to modify

1. **`kanka_wiki_updater/core/config.py`**
   - `Config`: add field `llm_thinking_level: str = ''` with a comment block
     (accepted values, unset = provider default, Gemini exempt).
   - `load_config()`: read `LLM_THINKING_LEVEL`, strip + lowercase, validate
     against `{'', 'off', 'minimal', 'low', 'medium', 'high'}`; raise
     `ValueError(f"Invalid LLM_THINKING_LEVEL={raw!r}: expected one of off, minimal, low, medium, high")`
     otherwise. Follow the `_get_*` helper style.
   - Compat layer: add module constant `LLM_THINKING_LEVEL = _config.llm_thinking_level`.

2. **`kanka_wiki_updater/llm/providers.py`**
   - `_openai_chat(...)`: when `config.LLM_THINKING_LEVEL` is non-empty, add
     `'reasoning_effort': config.LLM_THINKING_LEVEL` to the POST JSON body
     (skip entirely when empty — don't send `null`).
   - `_log_usage(...)`: include the active thinking level in the per-call
     stderr line, e.g. `[llm] provider=strata model=... prompt_tokens=... 
     completion_tokens=... total_tokens=... thinking=medium finish_reason=stop`
     (`thinking=off` when the setting is unset). Add a `thinking` parameter,
     threaded from `_openai_chat`; `gemini_chat` passes its own/exempt value.
   - `gemini_chat`: no `reasoning_effort` param (exempt).
   - Optional touch-up: mention `LLM_THINKING_LEVEL` in the `length_hint`
     strings for lmstudio/strata ("…or set LLM_THINKING_LEVEL=low in .env").

3. **`.env.example`** — new commented section after the `LLM_MAX_TOKENS`
   block:
   ```
   # Thinking/reasoning effort for the LLM: off | minimal | low | medium | high
   # (case-insensitive). Unset = provider default (no parameter sent).
   # LM Studio / Strata / OpenCode Zen map this to the OpenAI-standard
   # `reasoning_effort` request param; Gemini is not affected.
   # LLM_THINKING_LEVEL=medium
   ```

4. **`tests/test_core/test_config.py`** — new `TestThinkingLevel` class:
   - default unset (`''`), empty string unset, case-insensitivity
     (`LLM_THINKING_LEVEL=MEDIUM` → `'medium'`),
   - each valid value accepted,
   - invalid value raises `ValueError` containing `LLM_THINKING_LEVEL`.

5. **`tests/test_llm/test_providers.py`** — extend the mocked-`requests.post`
   tests:
   - with `config.LLM_THINKING_LEVEL = 'medium'` (monkeypatched like existing
     config tests), the POST JSON body contains `reasoning_effort: 'medium'`;
   - unset → key absent from the body;
   - usage log line includes `thinking=<level>` when set (and `thinking=off`
     when unset);
   - gemini path unchanged (no `reasoning_effort` in `generationConfig`).

## Reuse

- `load_config(env)` pure-function pattern — tests already use
  `load_config(_env(...))`; no fixture changes needed.
- `_parse_int`-style `ValueError` messages (`config.py`) — copy the phrasing.
- Existing mocked `requests.post` test style in `tests/test_llm/test_providers.py`.
- Compat-constant pattern at the bottom of `config.py`.

## Steps

- [x] 1. `config.py`: add `llm_thinking_level` field + parsing/validation + compat constant
- [x] 2. `providers.py`: inject `reasoning_effort` into `_openai_chat` body when set; touch up length hints
- [x] 3. `.env.example`: documented section
- [x] 4. Tests: config validation + provider body assertions
- [x] 5. `ruff check . --fix && ruff format . && pytest`

## Verification

- `pytest tests/test_core/test_config.py tests/test_llm/test_providers.py -v`
- `ruff check .`
- Manual: set `LLM_THINKING_LEVEL=low` in `.env`, run a sync against LM Studio /
  Strata, confirm the request body carries `reasoning_effort` (server-side logs
  or a debug print); set it to `bogus` and confirm a clear config-load error.
- Manual: with the setting unset, confirm requests are byte-identical to before
  (no extra param).

## Out of scope

- Per-provider thinking knobs with richer semantics (e.g. Gemini
  `thinkingBudget`/`thinkingLevel`, OpenCode Zen `thinking: {type, budget}`):
  deferred — revisit if users need Gemini control or token-budget control.
- Per-call overrides (all four `chat_json` call sites inherit the global
  setting automatically since `_openai_chat` reads `config` directly).