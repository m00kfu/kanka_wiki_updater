"""
Configuration for the Kanka session-note sync pipeline.

Reads settings from environment variables (or a local .env file via
python-dotenv). Copy .env.example to .env and fill in your values before
running anything.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _require(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"Missing required setting '{name}'. Copy .env.example to .env "
            f'and fill it in, or set it as an environment variable.'
        )
    return value


KANKA_TOKEN = _require('KANKA_TOKEN')
KANKA_CAMPAIGN_ID = _require('KANKA_CAMPAIGN_ID')
KANKA_BASE_URL = os.environ.get('KANKA_BASE_URL', 'https://api.kanka.io/1.0/')

# LM Studio's local server is OpenAI-compatible. Default port is 1234.
LMSTUDIO_BASE_URL = os.environ.get('LMSTUDIO_BASE_URL', 'http://localhost:1234/v1')
LMSTUDIO_MODEL = os.environ.get('LMSTUDIO_MODEL', 'local-model')

# Strata local server settings. Strata also exposes an OpenAI-compatible API.
# Only used when LLM_PROVIDER == "strata".
STRATA_BASE_URL = os.environ.get('STRATA_BASE_URL', 'http://localhost:8080/v1')
# Leave empty to auto-detect the loaded model from the server's GET /v1/models.
STRATA_MODEL = os.environ.get('STRATA_MODEL', '')
# Optional: only needed when the Strata server was started with an API key.
STRATA_API_KEY = os.environ.get('STRATA_API_KEY', '')

# Comma-separated journal types to ingest (e.g. "Session,One Shot,Draft").
# Leave empty or unset to fetch ALL journal types without filtering.
# Falls back to the old SESSION_JOURNAL_TYPE name for backward compatibility.
_raw_type = os.environ.get('SESSION_JOURNAL_TYPES', '').strip()
if not _raw_type:
    # Check old env var name (single string) for backward compat
    _old = os.environ.get('SESSION_JOURNAL_TYPE', '').strip()
    if _old:
        _raw_type = _old
if not _raw_type:
    _raw_type = 'Session'  # preserve old default
SESSION_JOURNAL_TYPES = [t.strip() for t in _raw_type.split(',') if t.strip()]

# Raise this if you're using a reasoning/"thinking" model -- those spend
# tokens on hidden chain-of-thought before the actual JSON answer, and if
# max_tokens runs out during that phase you'll get an empty response back.
# Every LLM call logs its real token usage to stderr
# ('[llm] provider=... completion_tokens=... finish_reason=...') -- use those
# numbers (observed max x1.5-2) to size this setting.
LLM_MAX_TOKENS = int(os.environ.get('LLM_MAX_TOKENS', '4096'))

# Default sampling temperature for the OpenAI-compatible providers (LM Studio,
# Strata, OpenCode Zen); Gemini uses GEMINI_TEMPERATURE instead.
LLM_TEMPERATURE = float(os.environ.get('LLM_TEMPERATURE', '0.2'))

# How long to wait for one LM Studio response before giving up on it, in
# seconds. Generating a few thousand tokens can legitimately take a while on
# consumer hardware -- especially with a reasoning model, or a high
# LLM_MAX_TOKENS -- so this defaults high. Raise it further if you're seeing
# timeout errors consistently rather than occasionally.
LLM_TIMEOUT_SECONDS = int(os.environ.get('LLM_TIMEOUT_SECONDS', '600'))

# Which LLM provider to use: "lmstudio" or "strata" (local OpenAI-compatible
# servers), "gemini" (Google API), or "opencode" (OpenCode Zen).
LLM_PROVIDER = os.environ.get('LLM_PROVIDER', 'lmstudio')

# Gemini-specific settings. Only required when LLM_PROVIDER == "gemini".
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '')
GEMINI_MODEL = os.environ.get('GEMINI_MODEL', 'gemini-2.5-flash-latest')
GEMINI_TEMPERATURE = float(os.environ.get('GEMINI_TEMPERATURE', '0.2'))
GEMINI_MAX_TOKENS = int(os.environ.get('GEMINI_MAX_TOKENS', '4096'))

# OpenCode Zen settings. Only required when LLM_PROVIDER == "opencode".
OPENCODE_API_KEY = os.environ.get('OPENCODE_API_KEY', '')
OPENCODE_MODEL = os.environ.get('OPENCODE_MODEL', 'openai/gpt-oss-120b')

# Validation: API keys required for cloud providers
if LLM_PROVIDER == 'gemini' and not GEMINI_API_KEY:
    raise ValueError(
        'LLM_PROVIDER is set to "gemini" but GEMINI_API_KEY is not set. '
        'Add your Google AI Studio API key to .env or set LLM_PROVIDER=lmstudio.'
    )
if LLM_PROVIDER == 'opencode' and not OPENCODE_API_KEY:
    raise ValueError(
        'LLM_PROVIDER is set to "opencode" but OPENCODE_API_KEY is not set. '
        'Add your OpenCode API key to .env or set LLM_PROVIDER=lmstudio.'
    )

# Optional cap on how many new journals to process in a single sync run
# (still oldest-first, by in-fiction date). Leave blank to process the
# whole backlog in one go. Can also be overridden per-run with `--limit N`
# on the command line, which takes priority over this default.
_raw_batch_limit = os.environ.get('JOURNAL_BATCH_LIMIT', '').strip()
if _raw_batch_limit:
    JOURNAL_BATCH_LIMIT = int(_raw_batch_limit)
elif len(SESSION_JOURNAL_TYPES) > 1:
    # Multiple journal types configured — ingest only the single oldest
    # across all those types per run to keep things manageable.
    JOURNAL_BATCH_LIMIT = 1
else:
    JOURNAL_BATCH_LIMIT = None

# Whether to generate relation suggestions during synopsis generation.
# Set to "false" or "0" to skip relation extraction entirely (synopsis-only mode).
_raw_relations = os.environ.get('GENERATE_RELATIONS', '').strip()
# Backward-compatible default: unset/empty means enabled.
GENERATE_RELATIONS = _raw_relations.lower() not in ('false', '0', '') if _raw_relations else True

# Where persistent state (pending changes, sync progress, applied-log) lives.
# Override with the DATA_DIR environment variable for a custom location.
default_data_dir: Path = Path.home() / '.local' / 'share' / 'kanka_wiki_updater'

# Backward-compat: if the old project-root ``data/`` exists and DATA_DIR was
# *not* explicitly set, keep using it so existing installs don't lose state.
if not os.environ.get('DATA_DIR'):
    legacy_data_dir = Path(__file__).resolve().parent.parent / 'data'
    if legacy_data_dir.is_dir():
        default_data_dir = legacy_data_dir

DATA_DIR = os.environ.get('DATA_DIR', str(default_data_dir))
