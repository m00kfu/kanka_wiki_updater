# M12+M13 — Typed callback contract for the ingest engine; stop printing from the shared core

Audit items: `.docs/maintainability-audit-2026-12-12.md` §2 M12 (line 189) + M13 (line 193). Part of the M-series refactor campaign (M1, M3, M9, M10 shipped; house style per `docs/plans/2026-12-13-m10-build-synopsis-proposal-refactor.md` and `docs/plans/2026-12-14-m11-journal-tag-dedup.md`).

**Combined plan decision:** M12 and M13 touch the same lines (`run_ingest`, `_process_journal`, the callback merge) and M13's routing design depends on M12's contract definition — shipping them together avoids double churn. One PR.

## Context

### M12 — the callback contract is magic strings, enforced nowhere

`run_ingest` emits 8 callback keys (`entity_started`, `llm_result`, `proposal_queued`, `new_entity_suggestion`, `journal_completed`, `sync_started`, `sync_completed`, `journal_entities_discovered`) via `cbs = _default_callbacks(); cbs.update(callbacks)` (`kanka_wiki_updater/sync/ingest_journal.py:450-452`) but never imports `sync_events`. Consequences:

- A caller passing a misspelled key (`'journal_complete'`, `'llmresult'`) is **silently ignored** — the default no-op masks the typo forever.
- `kanka_wiki_updater/sync/sync_events.py` defines `EVENT_*` SSE constants consumed only by web; its usage docstring (`sync_events.py:11-18`) has already drifted — it omits `sync_completed` from the callback example.
- `ingest_journal.py:17` has the typo `n_suggetsions` in its own callback docstring — second proof the contract has no single source of truth.
- The audit cites `sync_orchestrator.set_entity_status` validating against `ENTITY_STATUSES` with a clear `ValueError` (`sync_orchestrator.py:149-151`) as the in-repo pattern to copy.

### M13 — `run_ingest` prints progress directly instead of going through callbacks/logger

The shared core writes to stdout/stderr regardless of frontend (~18 print sites in `ingest_journal.py`): phase banners (`'Building character/location index...'`), fetch counts, per-journal headers and `(i/N) ... processed in MM:SS` timing, `!`-prefixed error lines, cancellation notices, and the final summary. The module docstring promises frontends receive "structured progress events **without parsing terminal output**", yet:

- The web backend (which drives `run_ingest` in a thread via `sync_orchestrator`) gets none of that output in its UI — it's pure noise in the Flask server log.
- The web retry-journal path (`_retry_body` → `_process_journal`, `review/web/__init__.py:1081-1091`) pollutes the same log with per-journal headers and cancellation lines.
- Tests that want to assert on any of it must capture stdout (none do today — verified: no test asserts ingest print output, so removing prints breaks no test).

Intended outcome: the callback contract is declared once with signatures, validated at the merge point (typos raise instead of vanishing), and the shared core emits no human-facing output of its own — frontends (CLI) own their presentation.

## Impact analysis (GitNexus, run 2026-12-14)

- `impact({target: "run_ingest", direction: "upstream"})` → **HIGH** risk by graph: 3 direct callers (`_run_body` @ `review/web/__init__.py:796-806`, `_body` @ `sync/sync_orchestrator.py:288-295`, `main` @ `ingest_journal.py:550-552`), 3 affected processes, 1 module (Sync).
- `impact({target: "_process_journal", direction: "upstream"})` → **HIGH**: 2 direct callers (`run_ingest`, `_retry_body` @ `review/web/__init__.py:1081`), 4 processes, 2 modules (Sync, Web).
- `impact({target: "_default_callbacks", direction: "upstream"})` → **HIGH**: 1 direct caller (`run_ingest`) + test importers (`tests/test_sync/test_ingest_callbacks.py:49,65,73,102,388,441`).

**Warning per AGENTS.md:** all three symbols carry HIGH risk flags. Risk is HIGH-by-graph but LOW-by-design: every caller is in-repo, and the fix preserves the dict-based public API (same 8 keys, same signatures, `callbacks=None` still valid). Mitigation = contract-preservation rule below + full existing suite green with no existing-test edits + new tests for the validation path.

## Approach

### M12 — contract declared once in `sync/sync_events.py`, validated at merge

1. **`IngestCallbacks` TypedDict** in `sync_events.py` — the single home for the 8 callback signatures (name + parameter types + one-line doc per key). Python ≥3.10 (`typing.TypedDict`, `X | None` syntax OK).
2. **`default_callbacks() -> IngestCallbacks`** — the no-op dict, moved here (contract + defaults + validation together). `ingest_journal._default_callbacks()` stays as a thin alias (tests import it by that name).
3. **`merge_callbacks(overrides: Mapping | None) -> IngestCallbacks`** — validates: unknown keys raise `ValueError` listing the offenders plus the valid-key list (mirrors the `set_entity_status` pattern the audit cites); known keys override defaults. `run_ingest` replaces `cbs.update(callbacks)` with `cbs = merge_callbacks(callbacks)`.
   - **Raise, not warn:** every in-repo caller passes either `None` or exactly-known keys (verified: web `/api/sync/run` callbacks dict `review/web/__init__.py:782-791` and retry dict `:1036-1046` both carry all 8 keys; orchestrator passes through; tests merge onto defaults). No external callers exist. Fail-fast is the point of the item.
   - Validation lives at the `run_ingest` entry only; `_process_journal` keeps accepting a pre-merged dict (the web retry path builds its own — both paths validated at their construction site or entry).
4. **Docstring drift fixes:** `sync_events.py` usage block updated (add `sync_completed`, point at `merge_callbacks`/`IngestCallbacks`); `ingest_journal.py:17` typo `n_suggetsions` → `n_suggestions`; module docstring usage example references the TypedDict.
5. **Web call sites unchanged** (they already pass exactly the 8 keys) — no edits needed in `review/web/__init__.py` for M12; optional: annotate the two dicts' construction to document conformance.

### M13 — core goes silent via `logging`; CLI owns presentation *(decision: Option A — logging logger)*

**Design:**

1. `logger = logging.getLogger(__name__)` at module level in `ingest_journal.py` (resolves to `kanka_wiki_updater.sync.ingest_journal`).
2. Route every print site by severity, using lazy `%`-style formatting:
   - **Progress/summary → `logger.info`**: phase banners, fetch counts, `N journal(s) are new; ...`, per-journal `(i/N) ... processed in MM:SS`, journal header + `+ N new entity suggestion(s)`, cancellation notices, `Removed N partial proposal(s)`, final `Queued N ...` / `Nothing to queue this run.`, review hint.
   - **Diagnostics/errors → `logger.warning`**: all `!`-prefixed lines (`! Error processing {name}: {e}`, `! Entity N not found in index`, `! LLM error scanning for new entities`, `! Skipping "{name}" -- matches existing entity`, `! Skipping ... empty draft_entry`). Warning (not error) because each is a handled condition with a fallback — the pipeline continues.
3. **CLI presentation stays in `main()`** via a small `_configure_cli_logging()` helper (called only from `main()`, never at import):
   - stdout `StreamHandler` at INFO with a filter excluding WARNING+ (`record.levelno < logging.WARNING`), stderr `StreamHandler` at WARNING — preserving today's stdout-progress / stderr-errors split.
   - `Formatter('%(message)s')` on both handlers so CLI output is byte-identical to the current bare prints (including the existing indentation/spacing in the message strings — those stay in the logged messages).
   - Configure the **module logger** (set level, attach handlers), not root — no global side effects for web/tests importing the package.
4. **Web server behavior**: records propagate to root; with no root handler configured, `logging.lastResort` emits only WARNING+ to stderr — so the Flask log gets diagnostics as proper log records and none of the progress spam (strictly better than today's raw stdout prints). No web code changes.
5. **`_debug()` (KANKA_DEBUG) stays as-is** — consolidating debug scaffolding is audit item L4, out of scope.
6. Docstring fix while here: the module docstring's CLI usage line references the dead module name `python -m kanka_wiki_updater.sync_pipeline` → `python -m kanka_wiki_updater.sync.ingest_journal` (the `if __name__ == '__main__'` argparse block already works under that invocation; `cli/__main__.py:8` help text agrees).

Print-site inventory (target: zero `print` in the core; only `_configure_cli_logging` handlers write in CLI mode):

| Site (`ingest_journal.py`) | Kind |
|---|---|
| `run_ingest`: index banner, `Fetching journals since`, `Fetched N journal(s)`, `N journal(s) are new; ...` (×2 variants), `(i/N) ... processed in MM:SS`, cancel notice, final `Queued N ...` / `Nothing to queue this run.`, review hint | progress/summary |
| `_process_journal`: journal header, `+ N new entity suggestion(s): ...`, `! Entity N not found in index`, `! Error processing {name}: {e}`, cancel notice, `Removed N partial proposal(s)` | progress + errors |
| `propose_new_entities`: `! LLM error scanning for new entities`, `! Skipping "{name}" -- matches existing entity`, `! Skipping "{name}" — empty draft_entry` | diagnostics |

Rejected alternatives (recorded for the audit trail): extending the callback contract with a `log(message, level)` key (contract grows past the 8 structured events and carries preformatted strings — closer to what M13 criticizes), and a hybrid callbacks+logging split (two mechanisms, web consumes neither half today).

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/sync/sync_events.py` | Add `IngestCallbacks` TypedDict, `default_callbacks()`, `merge_callbacks()`; update usage docstring (M12) |
| `kanka_wiki_updater/sync/ingest_journal.py` | `_default_callbacks()` → alias of `sync_events.default_callbacks`; `run_ingest` merges via `merge_callbacks`; M13 logging routing (all ~18 prints → `logger.info`/`logger.warning`, `_configure_cli_logging()` in `main()`); fix `n_suggetsions` typo + dead `sync_pipeline` docstring reference |
| `tests/test_sync/test_ingest_callbacks.py` | New tests: unknown key → `ValueError`; `merge_callbacks` override behavior; (M13-dependent) core emits no stdout during `run_ingest` |
| `kanka_wiki_updater/review/web/__init__.py` | **No functional change expected** — both callback dicts already pass exactly the 8 keys (confirm during implementation) |
| `ARCHITECTURE.md` §12 / `AGENTS.md` sync_events row | One-line description updates: sync_events now also owns the callback contract (minor doc sync) |

No existing test edits expected — `test_all_event_keys_present` asserts exactly the 8 keys (unchanged), cancellation tests pass `None`/default-merged dicts (unchanged), `test_process_journal.py` drives the real endpoint (unchanged behavior).

## Reuse

- Validation pattern: `sync_orchestrator.set_entity_status` `ValueError` against `ENTITY_STATUSES` (`sync/sync_orchestrator.py:149-151`) — cited by the audit as the house pattern.
- Defaults dict body: move `ingest_journal._default_callbacks()` (`:93-105`) verbatim into `sync_events.default_callbacks()`.
- `ENTITY_STATUSES` / `EVENT_*` constants stay put; `sync_events.py` remains stdlib-only (no Flask/web deps — ARCHITECTURE.md:239 constraint).
- Import direction: `ingest_journal` already imports from `.sync.relation_types` / `.synopsis_generator`; adding `.sync_events` import follows the same relative-import block (both halves of the dual-import try/except must list it — M11 precedent).

## Steps

- [x] 0. Re-run GitNexus `impact` on `run_ingest`, `_process_journal`, `_default_callbacks` right before editing; report results (done 2026-12-14 — see above; re-confirm at execution).
- [x] 1. M12: add `IngestCallbacks` + `default_callbacks()` + `merge_callbacks()` to `sync_events.py`; update its usage docstring.
- [x] 2. M12: rewire `ingest_journal.py` — `_default_callbacks()` alias, `run_ingest` uses `merge_callbacks`, fix docstring typo; keep the dual-import block consistent.
- [x] 3. M13: add module `logger`; convert all print sites per the severity table; add `_configure_cli_logging()` and call it from `main()`; fix the stale `sync_pipeline` docstring reference.
- [x] 4. Tests: unknown-key `ValueError`, non-callable-value `ValueError`, merge-override semantics, no-stdout regression (`capsys` empty during mocked `run_ingest`), caplog check that progress lines log at INFO; place in `tests/test_sync/test_ingest_callbacks.py`.
- [x] 5. Doc sync: `ARCHITECTURE.md` §12 + `AGENTS.md` sync_events description.
- [x] 6. `ruff format .` + `ruff check .`; full `pytest` — all green, no existing-test edits.
- [x] 7. Run `gitnexus_detect_changes()` before commit; confirm only expected symbols/flows affected.

## Verification

1. `pytest` full suite green — especially `tests/test_sync/test_ingest_callbacks.py`, `test_cancel_proposal_rollback.py`, `test_process_journal.py`, `tests/test_review/test_review_web.py` untouched and passing.
2. `ruff check .` clean.
3. Unit check: `merge_callbacks({'entity_startd': f})` raises `ValueError` naming the bad key; `merge_callbacks({'sync_started': f})` overrides the default; `merge_callbacks(None)` returns the 8 no-ops.
4. M13 regression: `run_ingest` with mocked client produces **no stdout and no stderr** (capsys empty; caplog shows the expected INFO/WARNING records); CLI `python -m kanka_wiki_updater.sync.ingest_journal --limit N` (or against real `.env`) still shows the familiar terminal output on stdout with `!` diagnostics on stderr.
5. Manual: launch web UI, run a sync — server log shows only structured callback activity (no raw progress prints); Sync tab SSE progress unchanged.
6. `gitnexus_detect_changes()`: expect changed symbols limited to `run_ingest`, `_process_journal`, `_default_callbacks`, `main`, new `sync_events` symbols; flows = ingest, retry, orchestrator — matching the impact analysis.