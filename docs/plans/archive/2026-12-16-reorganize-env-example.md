# Reorganize `.env.example`

## Context

`.env.example` has drifted into a messy mix as settings were added over time:

- The "Optional overrides" bucket lumps unrelated things together (Kanka base URL, LM Studio, journal types, rate limiting, `DATA_DIR`).
- Provider blocks (Strata, OpenCode, Gemini) sit after `LLM_PROVIDER`, but the huge `LLM_MAX_TOKENS` guidance comment block splits the LLM settings up.
- Several real settings are **undocumented**: `LLM_TEMPERATURE` (default 0.2), `LLM_TIMEOUT_SECONDS` (default 600), `JOURNAL_BATCH_LIMIT` (auto-1 when multiple journal types), `KANKA_DEBUG` (debug prints, `core/debug.py`), and the legacy `SESSION_JOURNAL_TYPE` fallback name.
- Section order doesn't match how someone setting this up thinks (required → Kanka → ingestion → LLM → behavior/storage).

Outcome: a clean, grouped template that documents every supported env var with accurate defaults, matching `load_config()` in `kanka_wiki_updater/core/config.py`.

## Env var inventory (from `core/config.py` + misc)

| Var | Default | Currently in .env.example? |
|---|---|---|
| `KANKA_TOKEN` | required | yes |
| `KANKA_CAMPAIGN_ID` | required | yes |
| `KANKA_BASE_URL` | `https://api.kanka.io/1.0/` | yes |
| `KANKA_REQUEST_INTERVAL` | 2.1 | yes |
| `KANKA_BURST_TOKENS` | 10 | yes |
| `KANKA_DEBUG` | unset (off) | **no** (`core/debug.py`) |
| `SESSION_JOURNAL_TYPES` (+ legacy `SESSION_JOURNAL_TYPE`) | unset = all types | yes (legacy alias not mentioned) |
| `JOURNAL_BATCH_LIMIT` | unset (auto-1 if >1 types) | **no** |
| `LLM_PROVIDER` | `lmstudio` | yes |
| `LMSTUDIO_BASE_URL` / `LMSTUDIO_MODEL` | localhost:1234 / `local-model` | yes |
| `STRATA_BASE_URL` / `STRATA_MODEL` / `STRATA_API_KEY` | localhost:8080/v1 / auto-detect / unset | yes |
| `GEMINI_API_KEY` / `GEMINI_MODEL` / `GEMINI_TEMPERATURE` / `GEMINI_MAX_TOKENS` | — / flash-latest / 0.2 / 4096 | yes |
| `OPENCODE_API_KEY` / `OPENCODE_MODEL` | — / gpt-oss-120b | yes |
| `LLM_MAX_TOKENS` | 4096 | yes (with a 10-line comment block) |
| `LLM_TEMPERATURE` | 0.2 | **no** |
| `LLM_TIMEOUT_SECONDS` | 600 | **no** |
| `LLM_THINKING_LEVEL` | unset | yes |
| `GENERATE_RELATIONS` | true | yes |
| `DATA_DIR` | `~/.local/share/kanka_wiki_updater` | yes (two example lines) |

Not documenting: `SSE_IDLE_TIMEOUT` (review/web/sse.py) — internal dev knob, too niche for the template.

## Approach (decided)

- Restructure into sections with **plain `# Section` comment headers** (not banner dividers), in setup order:
  1. **Required** — `KANKA_TOKEN`, `KANKA_CAMPAIGN_ID` (uncommented, placeholder values).
  2. **Kanka API** — base URL, request interval + burst tokens, `KANKA_DEBUG`.
  3. **Journal ingestion** — `SESSION_JOURNAL_TYPES` (note legacy alias), `JOURNAL_BATCH_LIMIT`.
  4. **LLM provider** — `LLM_PROVIDER` first, then one block per provider: LM Studio, Strata, Gemini, OpenCode.
  5. **LLM tuning (shared)** — `LLM_MAX_TOKENS` (**keep the full existing sizing-guidance block verbatim**), `LLM_TEMPERATURE`, `LLM_TIMEOUT_SECONDS`, `LLM_THINKING_LEVEL` (existing block verbatim).
  6. **Behavior & storage** — `GENERATE_RELATIONS`, `DATA_DIR` (default + legacy example kept).
- **Add all four undocumented vars**: `LLM_TEMPERATURE`, `LLM_TIMEOUT_SECONDS`, `JOURNAL_BATCH_LIMIT`, `KANKA_DEBUG`.
- Rules: every line stays commented except the two required keys; keep all existing values/defaults and comment wording verbatim where carried over; new comments ≤2 lines each.

## Proposed content

```dotenv
# Required
KANKA_TOKEN=your-kanka-personal-access-token
KANKA_CAMPAIGN_ID=12345

# Kanka API
# KANKA_BASE_URL=https://api.kanka.io/1.0
# KANKA_REQUEST_INTERVAL=2.1                    # min seconds between Kanka requests; 0 = disable proactive pacing
# KANKA_BURST_TOKENS=10                         # throttle burst capacity (idle time banks tokens); 1 = no bursting
# KANKA_DEBUG=1                                 # set to enable verbose [tag] debug prints on stderr

# Journal ingestion
# SESSION_JOURNAL_TYPES=Session,One Shot,Draft   # comma-separated; unset or empty = ingest ALL types
#                                                # (legacy alias SESSION_JOURNAL_TYPE still works)
# JOURNAL_BATCH_LIMIT=                           # max new journals per sync run; unset = unlimited
#                                                # (auto-defaults to 1 when multiple journal types are set)

# LLM provider selection ("lmstudio", "strata", "opencode", or "gemini")
# LLM_PROVIDER=lmstudio

# LM Studio settings (default provider; local OpenAI-compatible server)
# LMSTUDIO_BASE_URL=http://localhost:1234/v1
# LMSTUDIO_MODEL=local-model

# Strata settings (only needed when LLM_PROVIDER=strata)
# Strata is a local OpenAI-compatible server; it prints its API URL (ending in /v1) on startup.
# STRATA_BASE_URL=http://localhost:8080/v1
# STRATA_MODEL=            # empty = auto-detect the loaded model from the server
# STRATA_API_KEY=          # only if your Strata server was started with an API key

# Gemini settings (only needed when LLM_PROVIDER=gemini)
# GEMINI_API_KEY=your-google-ai-studio-api-key
# GEMINI_MODEL=gemini-2.5-flash-latest
# GEMINI_TEMPERATURE=0.2
# GEMINI_MAX_TOKENS=4096

# OpenCode Zen settings (only needed when LLM_PROVIDER=opencode)
# OPENCODE_API_KEY=your-opencode-api-key
# OPENCODE_MODEL=openai/gpt-oss-120b

# LLM tuning (shared by LM Studio / Strata / OpenCode Zen; Gemini uses its own GEMINI_* settings)

# Max output tokens per LLM response (not the context window). Default: 4096.
# [FULL EXISTING SIZING-GUIDANCE BLOCK KEPT VERBATIM — 10 comment lines]
# LLM_MAX_TOKENS=4096

# Default sampling temperature for the OpenAI-compatible providers.
# Gemini uses GEMINI_TEMPERATURE instead. Default: 0.2.
# LLM_TEMPERATURE=0.2

# Seconds to wait for one LLM response before giving up. Default: 600.
# Raise if you consistently see timeout errors.
# LLM_TIMEOUT_SECONDS=600

# [FULL EXISTING LLM_THINKING_LEVEL BLOCK KEPT VERBATIM]
# LLM_THINKING_LEVEL=medium

# Behavior & storage
# Set to "false" or "0" to skip relation extraction (synopsis-only mode)
# GENERATE_RELATIONS=true
# DATA_DIR=~/.local/share/kanka_wiki_updater  # default
# DATA_DIR=./data                              # project-local (legacy)
```

## Files to modify

- `.env.example` — full rewrite of content (grouping + missing vars).
- `README.md`, `AGENTS.md` — no changes needed (setup wording only names the required keys; guidance blocks stay accurate).

## Reuse

- Defaults and semantics taken verbatim from `kanka_wiki_updater/core/config.py` (`Config` dataclass + `load_config()`).
- Sizing guidance wording already in `AGENTS.md` "Prompt engineering notes" for the trimmed `LLM_MAX_TOKENS` comment.

## Steps

- [x] 1. Rewrite `.env.example` with the sectioned layout above (existing comment blocks carried over verbatim; four new vars added).
- [x] 2. Diff-check: every env var read by `load_config()` appears exactly once (grep audit against `config.py` keys).
- [x] 3. Sanity check: parse the file with python-dotenv to confirm no syntax surprises.
- [x] 4. Run `pytest tests/test_core -q` to confirm nothing depends on the file's exact shape.

## Verification

- Visual review of grouped file; required keys at top, commented elsewhere.
- Grep audit vs `config.py` env keys — no var read by code is missing, no phantom var documented.
- `.env.example` parse check via python-dotenv.
- `pytest` config tests still pass (they use explicit mappings, so should be unaffected).