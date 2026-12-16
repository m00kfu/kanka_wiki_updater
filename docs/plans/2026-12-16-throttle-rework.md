# Rework Kanka API throttling for faster reverts & batch approvals

## Context

Journal reverts and batch approvals are paced by a fixed **2.1 s start-to-start
interval** (`KankaClient._throttle()`, `kanka_wiki_updater/core/kanka_client.py:106`,
module-wide shared clock `_last_request_ts` + `_throttle_lock`). Every request —
each pagination page, each revert `get_relations` — pays the full 2.1 s.

A previous optimization (archived `docs/plans/archive/2026-12-13-speed-up-batch-approve.md`,
shipped) already removed redundant index rebuilds and memoized `get_relations`
per owner inside `apply_proposal`. What remains: the **fixed pacing itself**
(which idles the budget during long gaps — LLM calls during ingest, human
thinking time in the review UI) and revert's own per-relation-result
`get_relations` re-fetch (`kanka_wiki_updater/cli/revert.py:262` — N relation
results on the same owner = N identical fetches).

**User decisions (2026-12-16):** standard Kanka tier (~30 req/min) — don't raise
the average rate; **token-bucket throttle** (bank idle time into bursts); **also**
memoize `get_relations` per owner within a revert run.

## Approach

### 1. Token-bucket throttle (`core/kanka_client.py`)

Replace the fixed start-to-start clock with a token bucket:

- Module state: `_bucket_tokens: float` (starts full) + `_bucket_last_ts: float | None`,
  same `_throttle_lock`. Refill rate = `1 / KANKA_REQUEST_INTERVAL` tokens/sec,
  capped at `KANKA_BURST_TOKENS` (new config, default **10**).
- `_throttle()` under the lock (keeping today's sleep-inside-lock serialization,
  which is what makes concurrent callers share one budget):
  1. refill: `tokens = min(capacity, tokens + (now - last_ts) / interval)`
  2. if `tokens < 1`: `wait = (1 - tokens) * interval`, sleep it
  3. `tokens -= 1` (goes negative — the debt is carried so the *next* waiter's
     wait accounts for the reserved slot); stamp `last_ts = monotonic()`
- **Capacity 1 ≡ today's behavior exactly** (one token per interval), so the
  bucket is a strict generalization; `interval <= 0` still disables everything.
- 429-retry `skip_throttle` behavior unchanged; the bucket is untouched by
  server-paced retries.
- Class-level fallback for `__new__`-built clients: `_burst_capacity = 0.0`
  alongside the existing `_request_interval = 0.0` (no pacing without `__init__`).

Effect at default settings: after ≥21 s idle a revert/approve fires the first
10 requests back-to-back, then settles to 2.1 s spacing — same ~28 req/min
long-run average, dramatically faster batch bursts.

### 2. Config (`core/config.py`)

- `kanka_burst_tokens: int = 10` on `Config` dataclass + `_get_int(env,
  'KANKA_BURST_TOKENS', 10)` in `load_config` + module-level compat constant
  `KANKA_BURST_TOKENS` (same pattern as `KANKA_REQUEST_INTERVAL` at config.py:214/250).
- `KankaClient.__init__`: `self._burst_capacity = float(config.KANKA_BURST_TOKENS)`.
- `.env.example`: document `KANKA_BURST_TOKENS` next to `KANKA_REQUEST_INTERVAL`.

### 3. Revert-side memoization (`cli/revert.py`)

Mirror sync_engine's `rels_memo` pattern (`sync/sync_engine.py:700`,
`rels_memo.pop(apply_entity_id, None)` after every mutation, lines 293/335/386):

- `revert_relation_result(entity_id, rr, client, warnings=None, rels_memo=None)`
  (revert.py:254): fetch via memo (`owner_id not in rels_memo` →
  `client.get_relations(owner_id)`); `rels_memo.pop(owner_id, None)` after each
  successful delete/update/create relation. Default `None` → local dict per call,
  so existing direct-call tests keep working.
- Thread an optional `rels_memo` param through `revert_update_entry` →
  `_revert_entry` → `revert_journal`; `revert_journal()` creates one dict per
  call and passes it down (web route `revert_journal_route` needs no change —
  it calls `revert_journal`).
- CLI `main()` last-batch loop (revert.py ~384-391) creates one dict for its
  `revert_update_entry` calls too.
- Note: memo correctness relies on the same-owner reuse being within one revert
  run where every mutation pops the entry — the "re-fetch to match by target_id"
  comment (revert.py:255-258) stays true across runs; within a run, mutation
  invalidation keeps it true.

## Files to modify

- `kanka_wiki_updater/core/kanka_client.py` — bucket state, `_throttle()` rewrite, `__init__` attr, class fallback
- `kanka_wiki_updater/core/config.py` — `kanka_burst_tokens` + compat constant
- `.env.example` — document new var
- `kanka_wiki_updater/cli/revert.py` — `rels_memo` threading
- `tests/test_core/test_kanka_client.py` — update `TestRequestThrottling` + new bucket tests
- `tests/test_core/test_config.py` — burst-tokens default/custom/malformed
- `tests/test_cli/test_revert.py` — same-owner memo test (one `get_relations` for N results; mutation invalidates)
- `AGENTS.md` + `ARCHITECTURE.md` rate-limit notes (gotcha bullet + config list)

## Reuse

- Existing `_throttle_lock` / shared-clock structure and `skip_throttle` 429 path.
- sync_engine `rels_memo` pattern (fetch-if-missing + pop-after-mutation).
- `_get_int` config helper (config.py:137) + `KANKA_REQUEST_INTERVAL` compat pattern.
- Test harness: `TestRequestThrottling._make_client` + `_FakeClock` patching
  `kanka_wiki_updater.core.kanka_client._time`; `tests/test_cli/test_revert.py` mock clients.

## Steps

- [x] 0. GitNexus `impact` (upstream) on `_throttle`, `_request`, `revert_relation_result`,
      `revert_update_entry`, `_revert_entry`, `revert_journal` before editing; report blast
      radius (expect: kanka_client callers + review web revert route + CLI + tests).
- [x] 1. Config: `kanka_burst_tokens` field, `_get_int` wiring, compat constant; `.env.example`.
- [x] 2. `kanka_client.py`: bucket state + `_throttle()` rewrite + `__init__`/class fallback.
- [x] 3. `cli/revert.py`: thread `rels_memo` through the revert chain; CLI `main()` loop.
- [x] 4. Tests: throttle bucket (burst-through-capacity, idle refill, debt under
      consecutive callers, capacity=1 ≡ old behavior, shared across instances,
      interval<=0 disable); config tests; revert memo test.
- [x] 5. `ruff check . && ruff format .` + full `pytest`; update AGENTS.md/ARCHITECTURE.md notes.
- [ ] 6. `detect_changes()` before committing (AGENTS.md); commit.

## Verification

- `pytest` green incl. updated `TestRequestThrottling`; `ruff check .` clean.
- Manual: with `KANKA_DEBUG=1`, run a journal revert after an idle pause — first
  ~10 requests should fire back-to-back, then 2.1 s spacing; no 429 bursts.
- Batch-approve a multi-relation journal: confirm visibly faster wall time and
  that repeated same-owner relation undos during revert issue one `get_relations`.