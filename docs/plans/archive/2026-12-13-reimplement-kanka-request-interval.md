# Re-implement KANKA_REQUEST_INTERVAL (proactive request pacing)

## Context

The proactive Kanka rate-limit throttle was removed in commit `6e90742`
(2026-07-04, "rate limiting handled by `_request()`") after the python-kanka
migration made it dead config. Since then `KankaClient` only reacts to 429s
passively (`Retry-After` / `X-RateLimit-*`, exponential backoff, 15s cap,
8 retries — `core/kanka_client.py:79-105`). Bursty operations (e.g. batch
approve's per-proposal entity-index rebuilds) exhaust the rate budget and
then stall one 429 at a time. `KANKA_REQUEST_INTERVAL=2.1` still sits
commented in `.env.example` and AGENTS.md still describes the old throttled
behavior — both stale. This plan restores proactive pacing as a configurable
interval, reusing the old semantics (min seconds between requests, default
2.1s ≈ 28 req/min; Kanka allows ~30/min, ~90/min for subscribers).

## Approach (decisions locked with user)

- **Config:** add `kanka_request_interval: float = 2.1` to the `Config`
  dataclass, parsed in `load_config()` via the existing
  `_get_float(env, 'KANKA_REQUEST_INTERVAL', 2.1)` helper (same pattern as
  `llm_temperature`), plus a module-level `KANKA_REQUEST_INTERVAL` compat
  constant. `<= 0` disables pacing entirely.
- **Throttle — module-wide shared clock** (chosen over per-instance because
  all 12 production call sites construct a fresh `KankaClient()` per
  operation — `review/web/__init__.py:261,370,457,469,540,1017,1177`,
  `sync/ingest_journal.py:278`, `sync/sync_orchestrator.py:156`,
  `cli/revert.py:392,447`, `cli/reset_to_first.py:103` — so only a shared
  clock paces across web requests and background threads):
  - Module-level `_last_request_ts: float | None = None` +
    `_throttle_lock = threading.Lock()` in `core/kanka_client.py`.
  - `_throttle()`: under the lock, `wait = interval - (monotonic() - last)`;
    if `wait > 0` sleep, then stamp `_last_request_ts = monotonic()` at send
    time (start-to-start pacing). Sleeping *inside* the lock serializes
    concurrent callers (Flask threads, orchestrator thread) at the pacing
    interval — exactly the rate-budget behavior we want.
  - Called from `_request()` before the first HTTP attempt of each logical
    request. 429 retry attempts are NOT additionally paced (server
    `Retry-After` already paces them; keeps existing `test_rate_limit_*`
    `assert_called_with` sleep assertions valid).
- `KankaClient.__init__` reads `self._request_interval =
  float(config.KANKA_REQUEST_INTERVAL)` (same as `KANKA_BASE_URL`);
  overridable attribute for tests. No constructor signature change → no
  caller churn.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/core/config.py` | new `Config` field + `load_config` parse + compat constant |
| `kanka_wiki_updater/core/kanka_client.py` | `_throttle()` + call site in `_request()`; interval attr in `__init__` |
| `tests/test_core/test_config.py` | default + custom + malformed-value tests for the new field |
| `tests/test_core/test_kanka_client.py` | autouse fixture resetting module clock + interval=0 for existing tests; new throttle tests |
| `.env.example` | document the var (already present, uncomment/annotate if default changes) |
| `AGENTS.md` | rate-limit gotcha already describes 2.1s — verify/refresh wording |

## Reuse

- `_get_float(env, name, default)` — `core/config.py` (numeric env parsing
  with the project's error style).
- Existing client-test fixtures: `mock_session_cls` and
  `patch('kanka_wiki_updater.core.kanka_client._time')` for sleep
  assertions (`tests/test_core/test_kanka_client.py:347-401`).
- Old throttle semantics to mirror: commit `ac0d9c8` `kanka_client.py:31-35`
  (`_throttle()` sleeps `MIN_SECONDS_BETWEEN_REQUESTS - elapsed`).

## Steps

- [x] GitNexus `impact` on `KankaClient` + `_request` (done: MEDIUM, 6 direct
      importers; additive change) — re-run `detect_changes()` before commit.
- [x] `core/config.py`: field + parse + compat constant (default 2.1).
- [x] `core/kanka_client.py`: module clock + lock, `_throttle()`, wiring in
      `_request()`, interval attr in `__init__`.
- [x] Test isolation: autouse fixture in `test_kanka_client.py` that resets
      `kanka_client._last_request_ts = None` and monkeypatches
      `config.KANKA_REQUEST_INTERVAL` to 0 before each test — otherwise the
      2.1s default makes existing multi-request tests (pagination, 429
      retries) sleep for real and slows the suite.
- [x] Tests: config (default/custom/malformed) + client throttle (paces
      consecutive requests under patched `_time`; `<=0` disables; module
      clock shared across two client instances).
- [x] `ruff check . && ruff format . && pytest`.
- [x] GitNexus `detect_changes()` before commit (AGENTS.md rule).
- [x] Update `.env.example` comment (document `0` disables) + AGENTS.md
      rate-limit gotcha (re-true; note module-wide pacing). Move plan to
      `docs/plans/archive/` when shipped.

## Verification

- `pytest tests/test_core/test_config.py tests/test_core/test_kanka_client.py`
- Manual: `KANKA_REQUEST_INTERVAL=2.1` + `KANKA_DEBUG=1`, run a sync or
  batch-approve; confirm ≥2.1s between Kanka request starts (timestamps in
  debug log) and no 429 stalls. Set `0` → confirm no sleeps.
- `ruff check .` clean.