# Config refactor: `load_config()` + fix doc/code drift (H7, H8)

Date: 2026-12-13 · Source: maintainability audit H7 + H8 (.docs/maintainability-audit-2026-12-12.md)

## Context

`kanka_wiki_updater/core/config.py` does all its work at import time:

- `load_dotenv()` at :14 runs on import; `_require()` raises `RuntimeError` at :18-29.
- Unguarded `int()`/`float()` parses at :66 (`LLM_MAX_TOKENS`), :70 (`LLM_TEMPERATURE`),
  :77 (`LLM_TIMEOUT_SECONDS`), :87-88 (gemini), :104 (`JOURNAL_BATCH_LIMIT`) — bad values
  crash with a bare `ValueError` that doesn't name the env var.
- Provider validation at :92-102 raises `ValueError` at import.

Tests resort to `importlib.reload` gymnastics: `tests/test_core/test_config.py` (17 reload
sites) and `tests/test_llm/test_providers.py:575-610` (`TestConfigValidation` patches
`load_dotenv` + `os.environ`, reloads, restores). `tests/conftest.py:28-45` (`mock_env`
autouse fixture) re-implements the GENERATE_RELATIONS parse by hand.

H8 drift:

- **H8a** — config.py:41-43 comment says "Leave empty or unset to fetch ALL journal types",
  but :49-50 falls back to `'Session'`. Git 765da14 added the fallback deliberately
  ("preserve old default") without updating the comment, `.env.example` ("leave empty for
  all types"), or the test name `test_session_journal_types_empty_fetches_all` (asserts
  `['Session']`).
- **H8b** — config.py:119: `... not in ('false', '0', '') if _raw_relations else True` —
  the `''` member is unreachable (empty takes the `else True` branch).

## Decisions (user, 2026-12-13)

1. **H8a = full revert**: unset/empty `SESSION_JOURNAL_TYPES` → `[]` → no type filter →
   ingest ALL journal types. The `'Session'` fallback is removed entirely. ⚠️ Behavior
   change: existing installs that never set the var will start ingesting every journal type.
   Downstream already supports it: callers pass `SESSION_JOURNAL_TYPES or None` and
   `kanka_client.get_journals` (kanka_client.py:141-151) treats falsy as no-filter;
   tests/test_core/test_kanka_client.py:118 already covers `journal_types=[]`.
2. **H7 = full refactor + test migration**: `Config` dataclass + `load_config(env)` +
   thin module-constant compat layer; rewrite the reload-based tests.

## Consumer map (all read module attributes at call time — compat layer keeps them working)

- `llm/providers.py:21` — `from kanka_wiki_updater.core import config`; `config.X` at call
  time (:187, :193, :237-238, :271-272, :329, :364, :375, :393-394, :406, :419, :483-485).
- `core/kanka_client.py:42-49`, `core/db.py:64, :128` (`config.DATA_DIR`),
  `sync/ingest_journal.py:291`, `sync/synopsis_generator.py:664, :715`,
  `sync/relation_types.py:210, :248` (lazy), `sync/sync_orchestrator.py:160`,
  `review/web/__init__.py:1037, :1189`.
- `scripts/backfill_previous_entry_full.py:41` — only direct constant import (`DATA_DIR`).
- README/AGENTS.md do not document the journal-types default (verified).

## Approach

### 1. `Config` dataclass + `load_config(env=None) -> Config` (config.py)

- Frozen dataclass, fields = every current constant in snake_case
  (`kanka_token`, `kanka_campaign_id`, `kanka_base_url`, `lmstudio_base_url`,
  `lmstudio_model`, `strata_base_url`, `strata_model`, `strata_api_key`,
  `session_journal_types: list[str]`, `llm_max_tokens`, `llm_temperature`,
  `llm_timeout_seconds`, `llm_provider`, `gemini_api_key`, `gemini_model`,
  `gemini_temperature`, `gemini_max_tokens`, `opencode_api_key`, `opencode_model`,
  `journal_batch_limit: int | None`, `generate_relations: bool`, `data_dir: Path`).
  List stays `list` (not tuple) so `== ['Session']` style assertions and `or None` keep working.
- `load_config(env: Mapping[str, str] | None = None)`:
  - `env=None` → `load_dotenv()` then read `os.environ` (production behavior unchanged).
  - explicit mapping → pure: no dotenv, no env mutation, no filesystem surprises except the
    DATA_DIR legacy-dir check. This is the testable core.
- Env helpers with clear errors: `_require(env, name)` (same RuntimeError message),
  `_get_int(env, name, default)` / `_get_float(...)` wrapping parse errors as
  `ValueError(f"Invalid {name}={raw!r}: expected an integer/number")`, `_get_str`.
- Parsing rules:
  - **Journal types (H8a):** `_raw = (env.get('SESSION_JOURNAL_TYPES') or env.get('SESSION_JOURNAL_TYPE') or '').strip()`;
    split on `,`, strip, drop empties → list. **No `'Session'` fallback.** Old env var name
    still honored as a fallback source. `''`/unset → `[]`.
  - **GENERATE_RELATIONS (H8b):** `True` if raw empty/unset, else `raw.lower() not in ('false', '0')`.
  - **JOURNAL_BATCH_LIMIT:** explicit int wins; elif `len(types) > 1` → 1; else `None`.
    (With `[]` → `None` = whole backlog per run — matches the existing comment on that block.)
  - **DATA_DIR:** explicit `DATA_DIR` wins; elif legacy project-root `data/` exists → that;
    else `~/.local/share/kanka_wiki_updater`.
  - **Provider validation:** gemini/opencode key checks inside `load_config`, same
    `ValueError` messages verbatim.
- Module tail = thin compat layer: `_config = load_config()` then assign every current
  uppercase constant from `_config` (names unchanged). Import still raises on missing
  required vars (unchanged). `_require` becomes `_require(env, name)` (private; its two
  tests are updated).

### 2. Test migration

- `tests/test_core/test_config.py` — rewrite off `importlib.reload`/`os.environ` patching to
  `load_config(env={...})` calls (hermetic; no autouse `restore_env` fixture needed except
  where module-attribute behavior is still asserted). Expected changes:
  - `test_session_journal_types_default_to_single_session` → unset → `[]` (rename:
    `test_session_journal_types_unset_fetches_all`).
  - `test_session_journal_types_empty_fetches_all` → now literally true: `[]`.
  - `test_session_journal_type_old_name_still_works` → keep (`'Session,Draft'` → list).
  - `TestRequire` → `_require({'VAR': 'x'}, 'VAR')` / missing-key raise.
  - Validation tests → `load_config(env={'LLM_PROVIDER': 'gemini', 'GEMINI_API_KEY': ''})`
    raises `ValueError`.
  - New cases: malformed `LLM_MAX_TOKENS='abc'` → ValueError naming the var; explicit
    `DATA_DIR` honored; batch-limit auto=1 with 2+ types; `[]` types → batch limit `None`.
- `tests/test_llm/test_providers.py:575-610` `TestConfigValidation` — replace
  patch+reload with direct `load_config(env=...)` assertions.
- `tests/conftest.py` `mock_env` — keep `KANKA_TOKEN`/`KANKA_CAMPAIGN_ID` setdefaults;
  replace the hand-rolled GENERATE_RELATIONS re-parse with a direct
  `config.GENERATE_RELATIONS = True` assignment (session-scoped, same effect, no parsing).

### 3. Docs

- `kanka_wiki_updater/core/config.py` comments: journal-types block now states
  "unset/empty = ingest ALL journal types (no filter)"; batch-limit comment unchanged.
- `.env.example`: `SESSION_JOURNAL_TYPES` line already says "leave empty for all types" —
  correct after revert; clarify to "unset or empty = all types".
- `AGENTS.md`: add a gotcha line — `SESSION_JOURNAL_TYPES` comma-separated; unset/empty
  ingests all journal types; `JOURNAL_BATCH_LIMIT` auto-defaults to 1 when >1 types.
  Update the `core/config.py` module-table row if wording changes.

## Files to modify

- `kanka_wiki_updater/core/config.py` — refactor + H8 fixes.
- `tests/test_core/test_config.py` — migrate to `load_config(env=...)`, update expectations.
- `tests/test_llm/test_providers.py` — `TestConfigValidation` migration.
- `tests/conftest.py` — simplify `mock_env`.
- `.env.example`, `AGENTS.md` — doc sync.

## Reuse

- Exception messages verbatim from config.py:22-27, :93-101 (user-facing stability).
- `kanka_client.get_journals` falsy-means-no-filter behavior (already tested at
  tests/test_core/test_kanka_client.py:118) — no client changes needed.
- No new dependencies.

## Verification

- `ruff check . && ruff format .`
- `pytest` — full suite green (test count shifts only where tests were renamed/added).
- Manual: `python -c "from kanka_wiki_updater.core.config import load_config; c = load_config({'KANKA_TOKEN':'x','KANKA_CAMPAIGN_ID':'1'}); print(c.session_journal_types, c.journal_batch_limit, c.generate_relations)"` → `[] None True` (env-independent smoke test).
- Confirm web Sync tab + CLI still read config (attribute access unchanged).
- GitNexus `impact` on `load_config`/config consumers before edits; `detect_changes` before commit.
- Commit message must call out the H8a behavior change (unset now = all journal types).