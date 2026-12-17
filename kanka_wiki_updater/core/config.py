"""
Configuration for the Kanka session-note sync pipeline.

Reads settings from environment variables (or a local .env file via
python-dotenv). Copy .env.example to .env and fill in your values before
running anything.

For testability, :func:`load_config` is a pure function: pass an explicit
mapping to build a :class:`Config` without touching ``os.environ`` or the
.env file (``env=None`` keeps the production behaviour: load .env, then read
``os.environ``). The module-level constants at the bottom of this file are a
thin compatibility layer computed once at import time via ``load_config()``;
existing consumers read them as attributes on this module.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    """Resolved configuration snapshot. Build with :func:`load_config`."""

    kanka_token: str
    kanka_campaign_id: str
    kanka_base_url: str = 'https://api.kanka.io/1.0/'

    # Minimum seconds between Kanka API requests, enforced by a module-wide
    # shared clock in kanka_client (paces all clients in the process against
    # each other). Kanka allows ~30 req/min; subscribers ~90/min.
    # <= 0 disables proactive pacing (reactive 429 handling only).
    kanka_request_interval: float = 2.1

    # Burst capacity of the throttle's token bucket: idle time at the request
    # interval refills up to this many tokens, letting batch operations (reverts,
    # approvals) fire back-to-back before settling to kanka_request_interval
    # spacing. 1 == pure fixed pacing (no bursting).
    kanka_burst_tokens: int = 10

    # Local OpenAI-compatible server settings (LM Studio, Strata, llama.cpp,
    # etc.). Only used when llm_provider == "local".
    llm_base_url: str = 'http://localhost:1234/v1'
    # Empty string = auto-detect the loaded model from the server's GET /v1/models.
    llm_model: str = ''
    # Only needed when the server was started with an API key.
    llm_api_key: str = ''

    # Comma-separated journal types to ingest (e.g. "Session,One Shot,Draft").
    # Empty list = ingest ALL journal types without filtering.
    session_journal_types: list[str] = field(default_factory=list)

    # Raise this if you're using a reasoning/"thinking" model -- those spend
    # tokens on hidden chain-of-thought before the actual JSON answer, and if
    # max_tokens runs out during that phase you'll get an empty response back.
    # Every LLM call logs its real token usage to stderr
    # ('[llm] provider=... completion_tokens=... finish_reason=...') -- use those
    # numbers (observed max x1.5-2) to size this setting.
    llm_max_tokens: int = 4096

    # Default sampling temperature for the OpenAI-compatible providers (the
    # local server, OpenCode Zen); Gemini uses gemini_temperature instead.
    llm_temperature: float = 0.2

    # Thinking/reasoning effort for the LLM: one of "off", "minimal", "low",
    # "medium", "high" (case-insensitive). Empty string = unset, in which case
    # no thinking parameter is sent at all and the provider default applies.
    # The local OpenAI-compatible server and OpenCode Zen map this to the
    # OpenAI-standard `reasoning_effort` request param; Gemini is exempt (keeps
    # its own GEMINI_* settings, like temperature and max_tokens).
    llm_thinking_level: str = ''

    # How long to wait for one LLM response before giving up on it, in
    # seconds. Generating a few thousand tokens can legitimately take a while on
    # consumer hardware -- especially with a reasoning model, or a high
    # llm_max_tokens -- so this defaults high. Raise it further if you're seeing
    # timeout errors consistently rather than occasionally.
    llm_timeout_seconds: int = 600

    # Which LLM provider to use: "local" (a local OpenAI-compatible server such
    # as LM Studio or Strata), "gemini" (Google API), or "opencode" (OpenCode Zen).
    llm_provider: str = 'local'

    # Gemini-specific settings. Only required when llm_provider == "gemini".
    gemini_api_key: str = ''
    gemini_model: str = 'gemini-2.5-flash-latest'
    gemini_temperature: float = 0.2
    gemini_max_tokens: int = 4096

    # OpenCode Zen settings. Only required when llm_provider == "opencode".
    opencode_api_key: str = ''
    opencode_model: str = 'openai/gpt-oss-120b'

    # Optional cap on how many new journals to process in a single sync run
    # (still oldest-first, by in-fiction date). None = process the whole
    # backlog in one go. Auto-defaults to 1 when multiple journal types are
    # configured, so only the single oldest journal across all those types is
    # ingested per run. Can also be overridden per-run with `--limit N` on the
    # command line, which takes priority over this default.
    journal_batch_limit: int | None = None

    # Whether to generate relation suggestions during synopsis generation.
    # Synopsis-only mode is the default: relation extraction is skipped
    # unless explicitly enabled.
    generate_relations: bool = False

    # Where persistent state (pending changes, sync progress, applied-log)
    # lives. Override with the DATA_DIR environment variable for a custom
    # location.
    data_dir: Path = field(default_factory=lambda: Path.home() / '.local' / 'share' / 'kanka_wiki_updater')


def _require(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value:
        raise RuntimeError(
            f"Missing required setting '{name}'. Copy .env.example to .env "
            f'and fill it in, or set it as an environment variable.'
        )
    return value


def _parse_int(name: str, raw: str) -> int:
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f'Invalid {name}={raw!r}: expected an integer') from None


def _parse_float(name: str, raw: str) -> float:
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f'Invalid {name}={raw!r}: expected a number') from None


def _get_int(env: Mapping[str, str], name: str, default):
    raw = (env.get(name) or '').strip()
    return _parse_int(name, raw) if raw else default


def _get_float(env: Mapping[str, str], name: str, default):
    raw = (env.get(name) or '').strip()
    return _parse_float(name, raw) if raw else default


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build a :class:`Config` from environment settings.

    ``env=None`` loads ``.env`` via python-dotenv and reads ``os.environ``
    (production behaviour). Pass an explicit mapping for a pure, hermetic
    build -- no dotenv call, no environment mutation (tests use this).
    """
    if env is None:
        load_dotenv()
        env = os.environ

    kanka_token = _require(env, 'KANKA_TOKEN')
    kanka_campaign_id = _require(env, 'KANKA_CAMPAIGN_ID')

    # Comma-separated journal types to ingest (e.g. "Session,One Shot,Draft").
    # Unset or empty = ingest ALL journal types without filtering. Falls back
    # to the old SESSION_JOURNAL_TYPE name for backward compatibility.
    raw_type = (env.get('SESSION_JOURNAL_TYPES') or env.get('SESSION_JOURNAL_TYPE') or '').strip()
    session_journal_types = [t.strip() for t in raw_type.split(',') if t.strip()]

    llm_provider = env.get('LLM_PROVIDER', 'local')
    gemini_api_key = env.get('GEMINI_API_KEY', '')
    opencode_api_key = env.get('OPENCODE_API_KEY', '')

    # Hard break: the old "lmstudio" and "strata" providers were merged into a
    # single "local" provider. Fail fast on stale values instead of silently
    # connecting to the default localhost:1234.
    if llm_provider in ('lmstudio', 'strata'):
        raise ValueError(
            f'LLM_PROVIDER="{llm_provider}" no longer exists: the LM Studio and '
            'Strata providers were merged into a single "local" provider. Set '
            'LLM_PROVIDER=local and configure LLM_BASE_URL / LLM_MODEL / '
            'LLM_API_KEY in .env.'
        )

    # Validation: API keys required for cloud providers
    if llm_provider == 'gemini' and not gemini_api_key:
        raise ValueError(
            'LLM_PROVIDER is set to "gemini" but GEMINI_API_KEY is not set. '
            'Add your Google AI Studio API key to .env or set LLM_PROVIDER=local.'
        )
    if llm_provider == 'opencode' and not opencode_api_key:
        raise ValueError(
            'LLM_PROVIDER is set to "opencode" but OPENCODE_API_KEY is not set. '
            'Add your OpenCode API key to .env or set LLM_PROVIDER=local.'
        )

    # Whether to generate relation suggestions during synopsis generation.
    # Synopsis-only mode is the default: set "true" or "1" (anything that is
    # not "false"/"0") to enable relation extraction. Unset/empty = disabled.
    raw_relations = (env.get('GENERATE_RELATIONS') or '').strip()
    generate_relations = raw_relations.lower() not in ('false', '0') if raw_relations else False

    # Thinking/reasoning effort. Unset/empty = provider default (no parameter
    # sent). Case-insensitive; fail fast on anything the providers can't map.
    thinking_level = (env.get('LLM_THINKING_LEVEL') or '').strip().lower()
    _VALID_THINKING_LEVELS = ('off', 'minimal', 'low', 'medium', 'high')
    if thinking_level and thinking_level not in _VALID_THINKING_LEVELS:
        raise ValueError(
            f'Invalid LLM_THINKING_LEVEL={thinking_level!r}: expected one of ' + ', '.join(_VALID_THINKING_LEVELS)
        )

    # Backward-compat: if the old project-root ``data/`` exists and DATA_DIR
    # was *not* explicitly set, keep using it so existing installs don't lose
    # state.
    data_dir_env = (env.get('DATA_DIR') or '').strip()
    if data_dir_env:
        data_dir = Path(data_dir_env)
    else:
        data_dir = Path.home() / '.local' / 'share' / 'kanka_wiki_updater'
        legacy_data_dir = Path(__file__).resolve().parent.parent / 'data'
        if legacy_data_dir.is_dir():
            data_dir = legacy_data_dir

    return Config(
        kanka_token=kanka_token,
        kanka_campaign_id=kanka_campaign_id,
        kanka_base_url=env.get('KANKA_BASE_URL', 'https://api.kanka.io/1.0/'),
        kanka_request_interval=_get_float(env, 'KANKA_REQUEST_INTERVAL', 2.1),
        kanka_burst_tokens=_get_int(env, 'KANKA_BURST_TOKENS', 10),
        llm_base_url=env.get('LLM_BASE_URL', 'http://localhost:1234/v1'),
        llm_model=env.get('LLM_MODEL', ''),
        llm_api_key=env.get('LLM_API_KEY', ''),
        session_journal_types=session_journal_types,
        llm_max_tokens=_get_int(env, 'LLM_MAX_TOKENS', 4096),
        llm_temperature=_get_float(env, 'LLM_TEMPERATURE', 0.2),
        llm_thinking_level=thinking_level,
        llm_timeout_seconds=_get_int(env, 'LLM_TIMEOUT_SECONDS', 600),
        llm_provider=llm_provider,
        gemini_api_key=gemini_api_key,
        gemini_model=env.get('GEMINI_MODEL', 'gemini-2.5-flash-latest'),
        gemini_temperature=_get_float(env, 'GEMINI_TEMPERATURE', 0.2),
        gemini_max_tokens=_get_int(env, 'GEMINI_MAX_TOKENS', 4096),
        opencode_api_key=opencode_api_key,
        opencode_model=env.get('OPENCODE_MODEL', 'openai/gpt-oss-120b'),
        # Explicit value wins; otherwise auto-cap to 1 when multiple journal
        # types are configured (single oldest journal per run); None = unlimited.
        journal_batch_limit=_get_int(env, 'JOURNAL_BATCH_LIMIT', 1 if len(session_journal_types) > 1 else None),
        generate_relations=generate_relations,
        data_dir=data_dir,
    )


# ── Compatibility layer ─────────────────────────────────────────────────────
# Module-level constants, computed once at import time. Consumers read these
# as attributes on this module (``config.LLM_PROVIDER``); new code should
# prefer ``load_config()``. Import still raises on missing required settings.

_config = load_config()

KANKA_TOKEN = _config.kanka_token
KANKA_CAMPAIGN_ID = _config.kanka_campaign_id
KANKA_BASE_URL = _config.kanka_base_url
KANKA_REQUEST_INTERVAL = _config.kanka_request_interval
KANKA_BURST_TOKENS = _config.kanka_burst_tokens
LLM_BASE_URL = _config.llm_base_url
LLM_MODEL = _config.llm_model
LLM_API_KEY = _config.llm_api_key
SESSION_JOURNAL_TYPES = _config.session_journal_types
LLM_MAX_TOKENS = _config.llm_max_tokens
LLM_TEMPERATURE = _config.llm_temperature
LLM_THINKING_LEVEL = _config.llm_thinking_level
LLM_TIMEOUT_SECONDS = _config.llm_timeout_seconds
LLM_PROVIDER = _config.llm_provider
GEMINI_API_KEY = _config.gemini_api_key
GEMINI_MODEL = _config.gemini_model
GEMINI_TEMPERATURE = _config.gemini_temperature
GEMINI_MAX_TOKENS = _config.gemini_max_tokens
OPENCODE_API_KEY = _config.opencode_api_key
OPENCODE_MODEL = _config.opencode_model
JOURNAL_BATCH_LIMIT = _config.journal_batch_limit
GENERATE_RELATIONS = _config.generate_relations
DATA_DIR = str(_config.data_dir)


def active_max_tokens() -> int:
    """Return the default ``max_tokens`` for the currently configured provider.

    Gemini has its own cap (``GEMINI_MAX_TOKENS``); every other provider
    shares ``LLM_MAX_TOKENS``.  Single home for the provider→token-cap branch
    so pipeline code (e.g. synopsis regeneration) doesn't need to know
    provider internals.  Reads the module-level constants above, so tests can
    monkeypatch them.
    """
    return GEMINI_MAX_TOKENS if LLM_PROVIDER == 'gemini' else LLM_MAX_TOKENS
