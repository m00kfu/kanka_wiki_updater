# Kanka Wiki Updater — Agent Instructions

## Running the project

```bash
pip install -r requirements.txt        # once: requests, python-dotenv, json_repair, colorama, ruff, pytest, flask
python -m kanka_wiki_updater.review.web                   # web-based review UI at http://127.0.0.1:5555 (includes sync trigger)
python -m kanka_wiki_updater.cli revert                   # undo the most recent unreverted review batch
python -m kanka_wiki_updater.cli revert --journal ID-OR-TITLE   # undo every unreverted change from one journal
python -m kanka_wiki_updater.cli reset [-y]              # nuclear undo to first recorded state (-y auto-confirms)
```

The `reset_to_first` module itself also supports `--dry-run` (`python -m kanka_wiki_updater.cli.reset_to_first --dry-run`); the CLI subcommand only exposes `-y/--yes`.

Or install as a package and use the entry point:
```bash
pip install -e .
kanka-wiki-updater revert
kanka-wiki-updater reset
```

- Run **from the project root** (the directory containing `pyproject.toml`).
- `.env` is required: copy `.env.example`, fill in `KANKA_TOKEN`, `KANKA_CAMPAIGN_ID`, and at least one LLM provider config.
- Changes are verified by `ruff check` + manual testing.

## Linting & formatting

```bash
ruff check .          # lint all modules
ruff format .         # auto-format (run after editing)
ruff check . --fix    # auto-fix fixable issues
```

Configuration is in `pyproject.toml`. Line length: 120 chars.

## Testing

```bash
pytest                          # run all tests
pytest -v                       # verbose output
pytest tests/test_core/test_mentions.py   # single test file
pytest --cov=kanka_wiki_updater           # coverage report
bun test                        # frontend pure-logic tests (tests/js/, bun runtime)
```

Tests live in `tests/` mirroring the package structure:
- `test_core/` — config, kanka_client, mentions, state, colors (pure functions tested first)
- `test_llm/` — provider implementations
- `test_sync/` — ingest callbacks, sync orchestrator, sync pipeline, relation conflicts, sync events, attitude helpers, relation types & parsing, reciprocals
- `test_review/` — queue manager, review web routes
- `test_cli/` — revert command

I/O-heavy modules (kanka_client, sync_engine, ingest_journal) use pytest-mock to isolate external dependencies.

Frontend pure-logic tests live in `tests/js/` (diff computation, tree selectors, journal-URL guard, util helpers) and run with `bun test` (root `package.json` script) — no Python dependency. Some review-web tests also assert against the frontend module sources (fetch `/static/js/*.js`); when a module is renamed or split, re-point those assertions.

## Architecture at a glance

### Package layout
```
kanka_wiki_updater/
├── cli/                    # CLI entry points (revert, reset)
│   ├── __main__.py         # argparse dispatcher → subcommand handlers
│   ├── revert.py           # undo last applied batch, or every change from one journal (--journal)
│   └── reset_to_first.py   # nuclear undo to first journal state
├── core/                   # Core business logic
│   ├── config.py           # .env loading; required: KANKA_TOKEN, KANKA_CAMPAIGN_ID
│   ├── db.py               # SQLite lifecycle: connect/init_db/reset_db/transaction (DB at {DATA_DIR}/kanka_wiki_updater.db)
│   ├── default_attitudes.py # Starting attitude values per relation type (guideline for LLM prompts)
│   ├── entity_match.py     # Shared entity-name resolution (tiered resolver + strict matcher) & relation accessors
│   ├── kanka_client.py     # HTTP wrapper around Kanka API v1 (token-bucket throttle, ~1 req/2.1s + burst)
│   ├── mentions.py         # Entity resolution: [entity:N] links + fuzzy name matching
│   ├── prompts.py          # System/user prompt templates for LLM calls
│   ├── relation_vocabulary.py # Single source of truth for relation labels: attitudes, symmetric/inverse maps, seed set (all tables derive from here)
│   ├── state.py            # SQLite state API: sync cursor, pending queue, applied-log, processed journals
│   └── colors.py           # ANSI color helpers for CLI output
├── llm/                    # LLM provider abstraction
│   ├── client.py           # Sends prompts to OpenAI-compatible /v1/chat/completions
│   └── providers.py        # Local OpenAI-compatible server, Google Gemini, and OpenCode Zen implementations
├── sync/                   # Sync pipeline
│   ├── ingest_journal.py   # [backend only — never run directly] fetch journals → identify entities → LLM per entity → queue proposals
│   ├── sync_engine.py      # Apply proposals to Kanka: create/update/delete entities & relations
│   ├── sync_orchestrator.py# Job lifecycle: start/cancel/status with per-entity progress
│   ├── synopsis_generator.py # LLM-driven synopsis generation (used by ingest + review_web)
│   ├── sync_events.py      # SSE event constants + proposal kind/status constants + IngestCallbacks contract (validated merge)
│   ├── proposals.py        # Single proposal schema: TypedDicts, LLM error stub, constructors, validate_proposal, APPLY_RESULT_KEYS
│   └── relation_types.py       # Track known relation types, fuzzy matching, symmetric/inverse mappings (explicit DB paths, no DATA_DIR mutation)
├── review/                 # Review & queue management
│   ├── queue_manager.py    # Load/save pending_changes.json, edit proposal text/status/relation changes
│   └── web/                # Flask web UI (thin __init__.py app factory + sibling modules)
│       ├── __main__.py     # Entry point: python -m kanka_wiki_updater.review.web
│       ├── __init__.py     # App factory: blueprint registration + SSE-schema compat re-exports
│       ├── deps.py         # Shared runtime deps: KankaClient factory, _sync_lock, client wiring
│       ├── entity_index.py # Process-wide shared entity index cache (build/invalidate)
│       ├── sse.py          # SSE frame buffer, _emit_sse, _SSECallbackEmitter, stream_job_frames
│       ├── sync_jobs.py    # Job factory: _make_ingest_callbacks (run + retry share one wiring)
│       ├── revert_conflicts.py # Journal-revert conflict detection (cross-journal recency warnings)
│       ├── routes_review.py    # New/Reviewed tabs: queue, edit, approve/reject, apply, synopsis
│       ├── routes_sync.py      # Sync tab: run/output/cancel/status, retry-journal, entity results
│       ├── routes_revert.py    # Journal-granularity revert routes
│       ├── routes_meta.py      # Entity autocomplete, known relation types, tree state
│       └── static/js/          # Frontend ES modules (bundler-less; <script type="module"> + window.APP_DATA)
│           ├── main.js         # Entry: delegated click dispatcher, tab switching, keyboard shortcuts, loadProposals
│           ├── state.js        # Shared state + cross-module hooks (breaks import cycles)
│           ├── api.js          # fetch wrapper (apiCall)
│           ├── util.js         # DOM builders (makeEl/appendTextWithBreaks), stripHtml, isSafeJournalUrl
│           ├── diff.js         # normalizeDiffLines/computeDiff + DOM diff renderers
│           ├── ui.js           # Toasts, loading, shortcuts overlay, completion summary
│           ├── datalists.js    # Type/entity autocomplete datalists
│           ├── tree.js         # Sidebar journal-tree render + expand/selection state
│           ├── review.js       # Proposal detail pane, relation editor, edit mode
│           ├── actions.js      # Approve/reject/save/regenerate handlers
│           ├── sync.js         # Sync panel, applied-changes/revert, skipped entities, runSync
│           └── sync-stream.js  # SSE lifecycle (typed events, reconnect/poll fallback)
└── tests/                  # pytest suite (see below)
```

Repo root also holds one-off maintenance scripts under `scripts/` (e.g. `backfill_previous_entry_full.py`, which backfilled `previous_entry_full` into legacy applied entries). Planning docs live in `docs/plans/` (active) and `docs/plans/archive/` (shipped/historical); `.docs/` holds agent scratch material (brainstorms, design specs) and is gitignored.

### Key modules

| Module | Purpose |
|---|---|
| `core/config.py` | Loads `.env`; required: `KANKA_TOKEN`, `KANKA_CAMPAIGN_ID`. `Config` dataclass + `load_config(env)` (pure/testable); module-level constants are a compat layer computed at import. Defaults for LLM, rate limits, batch size. |
| `core/kanka_client.py` | Thin HTTP wrapper around Kanka API v1 (characters, locations, relations, journals). Throttled requests. |
| `core/entity_match.py` | Single home for name→id resolution: tiered `resolve_entity_name` (wiki link → exact → substring → difflib fuzzy) for apply-time, strict `exact_entity_match` for attitude/regenerate lookups; entity index building (`build_entity_index`, `build_name_map`, `get_or_build_index`) and relation accessors (`rel_target`, `rel_owner`, `rel_id`, `rel_fields`). Used by sync_engine, synopsis_generator, ingest_journal, revert, and review web. |
| `core/mentions.py` | Entity resolution: parses `[entity:N]` wiki links + fuzzy name-match fallback for plain-text mentions. Single source of truth for entity-link kinds (`ENTITY_KINDS`/`KINDS_ALT`) — all wiki-link regexes in the codebase compose from it. |
| `llm/client.py` | Sends prompts to OpenAI-compatible `/v1/chat/completions`. Parses JSON with `json_repair` fallback. |
| `llm/providers.py` | Provider implementations: local OpenAI-compatible server (LM Studio/Strata/etc.), Google Gemini, OpenCode Zen. Re-exports `chat_json()`. |
| `sync/ingest_journal.py` | **Ingest core:** entity index → fetch journals → identify entities → LLM per entity → queue proposals. Idempotent via processed-journal tracking. |
| `sync/sync_engine.py` | Apply proposals to Kanka: wiki-link parsing, exact/fuzzy matching, new entity creation, synopsis updates, relation CRUD with reverse-direction conflict detection. |
| `sync/sync_orchestrator.py` | Job lifecycle management: start/cancel/status APIs with per-entity progress tracking. Used by review_web Sync tab. |
| `sync/synopsis_generator.py`      | LLM-driven synopsis generation: prompt construction, response parsing, paragraph normalisation, journal-tag dedup/italics. Exports `build_synopsis_proposal()`, `regenerate_proposal()`; re-exports `build_entity_index()` from `core.entity_match`.
| `sync/proposals.py` | Single source of truth for the proposal dict shape: `Proposal`/`NewEntityProposal` TypedDicts, `LLMErrorStub` + `is_llm_error_stub()`, `make_error_stub_proposal()` / `make_update_proposal()` constructors, `validate_proposal()` (enforced by `sync_engine.apply_proposal`), and `APPLY_RESULT_KEYS` (the internal keys `routes_review` carries over on re-queue). |
| `core/default_attitudes.py`     | Starting attitude values per relation type (guideline for LLM prompts) |
| `sync/relation_types.py`        | Track known relation types, fuzzy matching, symmetric/inverse mappings. `RelationTypeTracker(db_path=...)` takes an explicit DB path (via `core.db.db_path`); no `config.DATA_DIR` mutation. |
| `review/queue_manager.py` | Queue I/O and in-memory manipulation over the SQLite `proposals` table: edit proposal text/status/relation changes, track known relation types. |
| `review/web/` | Flask app factory at http://127.0.0.1:5555 — three tabs: New (journal-tree grouping, pending new-entities first, then updates), Reviewed (applied/rejected with unified/side-by-side diff), Sync (SSE streaming, per-entity progress, cancel, retry-journal, and an Applied changes panel with journal-granularity revert). Supports inline editing, relation type autocomplete, regenerate, and synopsis-only approval. Split into sibling blueprint modules (`routes_review.py`, `routes_sync.py`, `routes_revert.py`, `routes_meta.py`) over shared infrastructure (`deps.py`, `entity_index.py`, `sse.py`, `sync_jobs.py`, `revert_conflicts.py`); `__init__.py` is the thin factory plus SSE-schema compat re-exports. Frontend is bundler-less ES modules under `static/js/` (entry `main.js`; feature modules per the layout tree above); cross-module callbacks go through `state.js` hooks to avoid import cycles, and all rendering uses the DOM API (no HTML string templates, no inline handlers — actions are `data-action` attributes handled by the delegated dispatcher). |
| `cli/revert.py` | Undoes applied changes in reverse order: relations + synopses first, new-entity deletions last. Default scope = most recent unreverted batch; `--journal <id-or-title>` reverts every unreverted change from one journal (newest batch first), deletes that journal's queue proposals, and un-marks it as processed so the next sync regenerates fresh proposals. The web Sync tab surfaces cross-journal conflict warnings when reverting that journal would roll entities back over changes applied by NEWER unreverted batches (first-touch recency — the most recent journal never warns). |
| `cli/reset_to_first.py` | Nuclear undo: resets all entities to their earliest recorded `previous_entry`, preserving the verbatim `previous_entry_full` so citation tags survive. Supports `--dry-run` (module) and `-y/--yes` (CLI). |
| `core/state.py` | State API over the SQLite DB at `{DATA_DIR}/kanka_wiki_updater.db`: sync cursor (`get/set_last_sync`), pending queue (`load_queue`, `save_queue`, `update_queue`, `append_to_queue`), applied-log (`log_applied_batch`, `get_last_applied_batch`, `get_applied_batches`, `mark_batch_reverted`), processed journals (`mark/unmark_journal_processed`, `get_processed_journal_ids`). |
| `core/db.py` | SQLite connection management: `connect()`, `init_db()` (schema + version), `reset_db()` (drops all seven tables), `transaction()`, `close_all()`. All entry points accept an optional explicit `path`/`data_dir` (default: `config.DATA_DIR`), so tests and multi-DB callers never mutate the module global. Tables: proposals, tree_state, meta, applied_batches, processed_journals, known_relation_types, sync_entity_results. |

## Gotchas & constraints

- **Planning-doc convention:** write new plans to `docs/plans/` named `YYYY-MM-DD-<slug>.md` (use the creation date). When a plan ships, move it to `docs/plans/archive/` with the same name. `docs/plans/` is the only tracked documentation location — everything else under `docs/` and all of `.docs/` are gitignored scratch/history; don't write plans anywhere else.
- **Nothing auto-publishes.** The pipeline only writes proposals to the SQLite `proposals` table. Changes reach Kanka only through the web UI (`review/web/__init__.py`) or `sync_engine.apply_proposal()` after human approval.
- **Journal date sorting:** journals are sorted by in-fiction date (`date` field or calendar fields), not creation timestamp, so synopses build chronologically even if sessions were logged out of order.
- **Known-names accumulation:** when multiple journals are processed in one sync run, new-entity names suggested by earlier journals are added to `known_names` so later journals don't re-propose them. `proposed_entry` drafts are NOT carried forward into the in-memory index — each journal's synopsis is generated against the original Kanka text. The real Kanka is untouched until review.
- **Entity creation during review:** approving a new-entity suggestion makes that entity immediately available as a relation target for update proposals reviewed later in the same session. If `sync_engine` can't read back an `entity_id` from Kanka's response, it won't resolve as a relation target this run — raw response is printed.
- **Relation ID quirks:** Kanka's API doesn't always return an `id` per relation in list responses. If create/update/delete relations misbehave, print a raw relation object and adjust the code accordingly (see README notes).
- **Rate limits:** proactive pacing is ON by default via a module-wide shared token bucket — `KANKA_REQUEST_INTERVAL` (default 2.1 s ≈ 28 req/min) is the refill rate, and `KANKA_BURST_TOKENS` (default 10) is the bucket capacity: idle time banks tokens so batches (journal reverts, approval applies) fire back-to-back before settling to the interval spacing. Every client in the process (Flask threads, sync orchestrator, CLI runs) draws from the same bucket. Set the interval to `0` to disable (reactive 429 handling only: `Retry-After`/exponential backoff, up to 8 retries); capacity 1 (or `KANKA_BURST_TOKENS=1`) disables bursting (pure fixed pacing). Kanka allows ~30 req/min (~90/min for subscribers) — lower the interval if you're under either limit.
- **Revert scopes & limitations:** default `revert` undoes only the most recent unreverted batch; `revert --journal` covers every unreverted change from one journal and un-marks that journal as processed (next sync regenerates it). Journal-granularity revert warns about entities also touched by other unreverted batches. Batches applied before the revert tool existed lack the detail (prior relation state, created entity IDs) to undo automatically.
- **Citation preservation:** applied entries record `previous_entry_full` (verbatim Kanka text including `[journal:N|...]` citation tags) alongside the citation-stripped `previous_entry`, so revert/reset restore citations. Legacy entries applied before this existed fall back to the stripped text (wipes citations); `scripts/backfill_previous_entry_full.py` recovers the chain-provable ones. Entries whose previous state can't be proven (manual Kanka edits, ingest-order gaps) keep the stripped fallback.
- **Synopsis-only mode:** synopsis-only is the DEFAULT — relation extraction is skipped unless `GENERATE_RELATIONS=true` (or `1`) is set.
- **LLM providers:** defaults to `local` — any local OpenAI-compatible server (LM Studio, Strata, llama.cpp, ...). Set `LLM_BASE_URL` to the server's `/v1` URL (default `http://localhost:1234/v1`), `LLM_MODEL` (empty = auto-detect the loaded model from `GET /v1/models`), and optionally `LLM_API_KEY` (only if the server was started with a key). The old `lmstudio`/`strata` provider ids were merged into `local` and now fail fast with a merge hint. Set `LLM_PROVIDER=gemini` plus `GEMINI_API_KEY` + `GEMINI_MODEL` in `.env` to use Google Gemini, or set `LLM_PROVIDER=opencode` plus `OPENCODE_API_KEY` (+ optional `OPENCODE_MODEL`) for OpenCode Zen. Provider logic lives in `llm/providers.py`. If you see JSON parsing failures, try a model that's better at structured output, or lower `temperature`.
- **Batch limit:** `JOURNAL_BATCH_LIMIT` controls how many journals are processed per sync run. Defaults to 1 when multiple journal types are configured; unset for unlimited.
- **Journal types:** `SESSION_JOURNAL_TYPES` is comma-separated; unset/empty ingests ALL journal types (no filter). The old `SESSION_JOURNAL_TYPE` name still works as a fallback source.
- **GitNexus index freshness:** after committing code changes (`.py`/`.js`/tests), refresh the graph with `node .gitnexus/run.cjs analyze` from the project root (~10s incremental for this repo) so `impact`/`detect_changes`/`query` reflect the new state. The analyze run also updates the symbol/relationship/flow counts in the generated GitNexus block below automatically — don't hand-edit those.

## External references

- **Kanka API v1 docs:** https://app.kanka.io/api-docs/1.0/overview — the canonical reference for all Kanka endpoint parameters, response shapes, and rate limits. Refer to this when updating `core/kanka_client.py` or debugging unexpected responses.

## Prompt engineering notes

- The LLM system prompt enforces strict JSON output (no markdown fences, escaped quotes/backslashes). If parsing fails frequently: switch to a model with better structured-output capability or lower `temperature`. All providers use the same format; just set the appropriate `LLM_PROVIDER` and API key.
- For reasoning/"thinking" models: increase `LLM_MAX_TOKENS` and `LLM_TIMEOUT_SECONDS` — hidden chain-of-thought consumes tokens and time. This applies to all providers.
- Every LLM call logs real token usage to stderr (`[llm] provider=... model=... prompt_tokens=... completion_tokens=... finish_reason=...`). Size `LLM_MAX_TOKENS` from observed data (~1.5–2× the max `completion_tokens` you see); `finish_reason=length` means the cap is too low.

<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **kanka_wiki_updater** (4354 symbols, 8432 relationships, 279 execution flows). Use the GitNexus MCP tools to understand code, assess impact, and navigate safely.

> Index stale? Run `node .gitnexus/run.cjs analyze` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? `npx gitnexus analyze` (npm 11 crash → `npm i -g gitnexus`; #1939).

## Always Do

- **MUST run impact analysis before editing any symbol.** Before modifying a function, class, or method, run `impact({target: "symbolName", direction: "upstream"})` and report the blast radius (direct callers, affected processes, risk level) to the user.
- **MUST run `detect_changes()` before committing** to verify your changes only affect expected symbols and execution flows. For regression review, compare against the default branch: `detect_changes({scope: "compare", base_ref: "master"})`.
- **MUST warn the user** if impact analysis returns HIGH or CRITICAL risk before proceeding with edits.
- When exploring unfamiliar code, use `query({search_query: "concept"})` to find execution flows instead of grepping. It returns process-grouped results ranked by relevance.
- When you need full context on a specific symbol — callers, callees, which execution flows it participates in — use `context({name: "symbolName"})`.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method without first running `impact` on it.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit changes without running `detect_changes()` to check affected scope.

## Resources

| Resource | Use for |
|----------|---------|
| `gitnexus://repo/kanka_wiki_updater/context` | Codebase overview, check index freshness |
| `gitnexus://repo/kanka_wiki_updater/clusters` | All functional areas |
| `gitnexus://repo/kanka_wiki_updater/processes` | All execution flows |
| `gitnexus://repo/kanka_wiki_updater/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
|------|---------------------|
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->
