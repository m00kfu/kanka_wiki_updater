# Architecture — Kanka Wiki Updater

> Code Intelligence Graph: **1449 symbols | 3381 relationships | 125 execution flows**

## Overview

This tool automates the maintenance of a [Kanka](https://kanka.io) RPG campaign wiki from session journal entries. It fetches new journals, uses an LLM to propose synopsis updates and entity changes for every character/location mentioned, then presents those proposals to a human reviewer who approves or rejects them one-by-one. Nothing reaches Kanka without human sign-off.

```
┌──────────────┐    ┌───────────────┐    ┌──────────────┐    ┌──────────────┐
│  sync/       │───▶│  review/web/  │───▶│ kanka_client │───▶│ KANKA API    │
│  ingest      │    │  Flask UI :5555│   │              │    │ v1           │
│  proposes    │◀───│ approve/reject│◀───│ HTTP wrapper │    └──────────────┘
│  changes     │    └───────┬───────┘    └──────────────┘               ▲
│             │         apply                                          │
│  SQLite DB  │                                              revert     │
│  proposals  │                                                    ▼    │
└──────┬───────┘    ┌──────────────┐    ┌──────────────┐    ┌──────────┐
       │            │  applied-log │───▶│  cli/revert  │───▶│ Kanka    │
       └───────────▶│  (SQLite)    │    │  batch/journal│   │          │
                    └──────────────┘    └──────────────┘    └──────────┘
```

**Core principle: nothing auto-publishes.** The sync pipeline writes proposals to the SQLite `proposals` table. Changes reach Kanka only through `review/web/` (web UI) or `sync_engine.apply_proposal()` after human approval. `cli/revert.py` undoes the most recent unreverted batch — or every unreverted change from one journal — and `cli/reset_to_first.py` provides a nuclear undo to first recorded state.

## Functional Areas

### 1. Configuration — `core/config.py`
Loads `.env` settings (via `python-dotenv`): required `KANKA_TOKEN`, `KANKA_CAMPAIGN_ID`. Optional: `DATA_DIR` (default `~/.local/share/kanka_wiki_updater`), `SESSION_JOURNAL_TYPES` (comma-separated journal type filter), `GENERATE_RELATIONS` (default false = synopsis-only mode; true enables relation extraction), `JOURNAL_BATCH_LIMIT`, `KANKA_REQUEST_INTERVAL`, `LLM_PROVIDER` + per-provider settings, `LLM_MAX_TOKENS`, `LLM_TIMEOUT_SECONDS`.

### 2. Database — `core/db.py` + `core/state.py`
All state lives in one SQLite database at `{DATA_DIR}/kanka_wiki_updater.db` with six tables:

| Table | Contents |
|---|---|
| `proposals` | The pending review queue (proposal JSON payloads + status) |
| `tree_state` | Journal-tree expansion state for the New tab UI |
| `meta` | Key/value metadata incl. sync cursor and `schema_version` |
| `applied_batches` | Audit log of applied changes (run_id, timestamp, entries JSON, reverted flag) |
| `processed_journals` | Idempotency guard: journal IDs already ingested |
| `known_relation_types` | Approved relation type labels for autocomplete/fuzzy matching |

- **`db.py`** — connection lifecycle: `connect()`, `init_db()` (schema + version seed), `reset_db()` (drops all six tables), `transaction()`, `close_all()`. Schema is initialized on web server startup.
- **`state.py`** — state API: sync cursor (`get_last_sync`/`set_last_sync`), queue (`load_queue`, `save_queue`, `update_queue`, `append_to_queue`), applied-log (`log_applied_batch`, `get_last_applied_batch`, `get_applied_batches`, `mark_batch_reverted`), processed journals (`mark_journal_processed`, `unmark_journal_processed`, `get_processed_journal_ids`).

### 3. Kanka API Client — `core/kanka_client.py`
Thin HTTP wrapper around Kanka API v1. `KankaClient` methods for characters, locations, organizations, creatures, relations, and journals; `create_organization` for new-entity proposals. Throttles requests through a module-wide shared token bucket (~1 req/2.1s refill, `KANKA_BURST_TOKENS` capacity lets batches burst).

### 4. Entity Mentions — `core/mentions.py`
Entity resolution utilities:
- **`strip_html()`** — strips HTML tags from synopsis text
- **`linked_entity_ids()`** — parses `[entity:N]` wiki links in text
- **`fuzzy_name_matches()`** — plain-text names that match known entities (first-word matching)
- **`find_unlinked_mentions()`** — detects unlinked plain-text mentions as warnings
- **`auto_link_entry()`** / **`add_missing_entity_tags()`** — auto-link entity names in proposed text
- **`normalize_text()`** — whitespace/accent normalization used for comparison and revert-chain validation

### 5. Progress Tracking — `core/progress.py`
In-memory tracker with Unicode progress bar using `\r` carriage return for in-place terminal updates (disabled on Windows).

### 6. LLM Integration — `llm/client.py`, `llm/providers.py`
- **`llm/client.py`** re-exports `chat_json(prompt)` as a convenience entry point
- **`llm/providers.py`** provides provider implementations: `lmstudio_chat()` (LM Studio's OpenAI-compatible server), `strata_chat()` (local Strata server, model auto-detection via `GET /v1/models`), `gemini_chat()` (Google Gemini), and `opencode_chat()` (OpenCode Zen). The dispatcher `chat_json()` routes based on the `LLM_PROVIDER` env var (`"lmstudio"`, `"strata"`, `"gemini"`, `"opencode"`). Parses JSON output with `json_repair` fallback (`_extract_json`), detects truncated responses (`_looks_truncated`), and logs real per-call token usage to stderr (`_log_usage`).

### 7. Synopsis Generation — `sync/synopsis_generator.py`
Shared LLM-driven synopsis generation used by both ingest_journal and the review UI:
- **`build_synopsis_proposal()`** — core function: builds prompts, calls the LLM, parses response, normalises paragraphs, deduplicates journal tags, injects `<i>` italics into citation tags
- **`regenerate_proposal()`** — re-runs proposal generation for an existing queue proposal (review UI regenerate button)
- **`build_entity_index()`** — one-pass index of all characters/locations/organizations/creatures keyed by entity_id
- **`relation_summary()`** — human-readable relation summary for LLM prompts
- **`JOURNAL_LINK_RE`** — regex for `[journal:N|...]` citation tags (shared with revert/backfill logic)
- **`_is_known_entity()`** — filters false-positive new-entity suggestions (accent-insensitive, substring/fuzzy matching)

### 8. Prompt Templates — `core/prompts.py`
System and user prompt templates for synopsis updates and new-entity detection. Strict JSON schema enforcement: no markdown fences, escaped quotes/backslashes. Preserves `[entity:N]` wiki link tokens character-for-character.

### 9. Ingest Engine — `sync/ingest_journal.py`
The shared ingestion core (backend only — never run directly). Orchestrates the full fetch→analyze→propose cycle:

1. **`build_entity_index()`** — gathers all known entities + their current synopses and relations into an in-memory index
2. Fetches journals since last sync cursor via `KankaClient.get_journals()`
3. **`find_mentioned_entities()`** — parses `[entity:N]` links + fuzzy name matches per journal
4. For each mentioned entity, calls the LLM through **`build_synopsis_proposal()`** to generate a revised synopsis and relation changes (relation extraction only runs when `GENERATE_RELATIONS=true` — the default is synopsis-only)
5. Applies relation changes locally so subsequent journals see updated drafts (**"memory index"** carry-forward)
6. Identifies new entities via **`propose_new_entities()`**
7. Appends all proposals to the SQLite `proposals` table

Idempotent: tracks processed journal IDs in the `processed_journals` table. Uses pluggable callbacks for progress reporting.

### 10. Sync Orchestrator — `sync/sync_orchestrator.py` (job lifecycle)
Manages sync job lifecycle for background execution (used by web UI):
- **`start_sync(callbacks, cancelled_event, limit)`** — runs ingest in a daemon thread, returns a job ID
- **`cancel_sync(job_id)`** — marks a running job as cancelled
- **`get_job_status(job_id)`** / **`list_jobs()`** — query job status and progress
- Thread-safe job state protected by `_lock`; per-job entity progress tracking

### 11. Sync Engine — `sync/sync_engine.py` (apply to Kanka)
Business logic for pushing proposals back to the Kanka API:
- **`resolve_entity(client, name, entity_index_cache)`** — resolves an entity name to its ID via wiki-link parsing, exact match, substring match, or fuzzy matching
- **`build_entity_index(client)`** — one-pass index keyed by `entity_id`
- **`apply_proposal(client, proposal, entity_index_cache)`** — applies a single proposal: creates new entities (character/location/organization/creature), updates synopsis text, and handles relation create/update/delete with conflict detection for reverse-direction duplicates. Records `relation_results` (including the actual relation owner for reciprocals) and `created_*` keys on applied entries so batches are fully revertible.

### 12. Sync Events — `sync/sync_events.py` (event constants + callback contract)
Defines the contract between frontends (web, CLI) and `ingest_journal.run_ingest()`:
- Event types: `EVENT_ENTITY_PROGRESS`, `EVENT_PROPOSAL_PUSHED`, `EVENT_STATUS_CHANGE`, `EVENT_SYNC_START`, `EVENT_SYNC_COMPLETE`
- Entity statuses: `'pending'`, `'processing'`, `'done'`, `'skipped'`, `'error'`
- Callback contract: `IngestCallbacks` (TypedDict) declares all 8 callbacks `run_ingest` emits; `default_callbacks()` provides no-op implementations; `merge_callbacks(overrides)` validates a caller mapping (unknown keys or non-callable values raise `ValueError` instead of being silently ignored)

### 13. Relation Support — `sync/relation_types.py`, `sync/default_attitudes.py`
- **`relation_types.py`**: tracks known relation types, fuzzy matching, symmetric/inverse mappings; seeds from defaults on first run; approved types persist to the `known_relation_types` table
- **`default_attitudes.py`**: suggested starting attitude values (−80 to +85) per relation type, used as LLM prompt guidelines

### 14. Queue Manager — `review/queue_manager.py`
Queue I/O and in-memory manipulation over the SQLite `proposals` table:
- **I/O**: `load_queue()`, `save_queue()`, `get_tracker()`
- **In-memory helpers**: `edit_proposal_text()`, `update_status()`
- **Relation CRUD**: `add_relation_change()`, `delete_relation_change()`, `update_relation_change()`
- **Types**: `add_known_relation_type()`

### 15. Web Review — `review/web/` (Flask UI)
Web-based review UI at `http://127.0.0.1:5555`, three tabs:
- **New** — journal-tree grouping (`/api/tree-state`); new-entity suggestions first, then pending updates
- **Reviewed** — applied/rejected proposals with unified/side-by-side diff views
- **Sync** — run sync from the browser with SSE output streaming (`/api/sync/run`, `/api/sync/output`), per-entity progress, cancel (`/api/sync/cancel`), per-journal retry (`/api/sync/retry-journal`), and an **Applied changes** panel (`/api/revert/journals`, `/api/revert/journal`) for journal-granularity revert with cross-journal conflict warnings

Other routes: proposal status/edit/relation/sync/regenerate endpoints, `/api/entities`, `/api/known-relation-types`. Uses `sync_orchestrator.start_sync()` for background execution.

> **Note:** The standalone CLI review tool (`review.py`) has been removed. All review is done through the web UI.

### 16. Revert — `cli/revert.py`
Two scopes, both undoing in reverse-apply order (relations + synopses first, new-entity deletions last):
- **Default**: undo the single most recent *unreverted* batch (`get_last_applied_batch()` → reverse each entry → `mark_batch_reverted()`).
- **`--journal <id-or-title>`** (`revert_journal()`): undo *every* unreverted change originating from one journal, newest batch first (`collect_journal_batches()`); then `purge_journal_proposals()` deletes that journal's queued proposals and `unmark_journal_processed()` lets the next sync regenerate genuinely fresh proposals. The web UI surfaces cross-journal conflict warnings (entities also touched by other unreverted batches) before applying.

Reverts restore `previous_entry_full` (verbatim text with citation tags) when available.

### 17. Reset to First — `cli/reset_to_first.py`
Nuclear undo: reads the applied log, deduplicates by entity name (first occurrence wins), and PATCHes each unique entity's synopsis back to its earliest recorded `previous_entry`, preserving the verbatim `previous_entry_full` so citation tags survive. Supports `--dry-run` (module entry point) and `-y/--yes` auto-confirm (CLI subcommand).

### 18. Maintenance Scripts — `scripts/`
One-off data migrations, not part of the package:
- **`backfill_previous_entry_full.py`** — fills `previous_entry_full` into legacy applied entries via the validated chain rule (`normalize_text(strip(Eₙ₋₁.proposed_entry)) == normalize_text(Eₙ.previous_entry)`), mirroring values into the `proposals` table. Idempotent; dry-run by default (`--apply` to write).

## Key Execution Flows

### Flow A: Ingest Engine (shared core)
```
ingest_journal.run_ingest(client, callbacks, limit, cancelled_event)
  ├── build_entity_index()                    → kanka_client (characters, locations, relations)
  ├── KankaClient.get_journals(since=cursor)  → KANKA API (fetch new journals since cursor)
  └── for each journal:
        find_mentioned_entities(journal_text)   → mentions.py
          ├── strip_html() / linked_entity_ids() / fuzzy_name_matches()
        propose_new_entities(journal, names)    → LLM new-entity scan
        for each mentioned entity:
          callbacks['entity_started'](name, jnl)
          build_synopsis_proposal(entity_id, entity, journal, index)
            └── chat_json(system_prompt + user_prompt)  → llm/providers.py:chat_json()
                 ├── lmstudio_chat() | strata_chat() | gemini_chat() | opencode_chat()
                 └── _extract_json(raw_response)        → json_repair fallback
          callbacks['llm_result'](name, jnl, ok, data)
          apply_relation_changes_locally(draft)    → memory index carry-forward
  ├── state.append_to_queue(proposals)           → state.py (SQLite proposals table)
  ├── state.mark_journal_processed(...)          → idempotency guard
  └── callbacks['sync_completed'](total_proposals, total_new_entities)
```

### Flow B: Web Review & Apply
```
review/web/__init__.py (Flask app :5555)
  ├── GET /                          → three-tab UI (New / Reviewed / Sync)
  ├── GET /api/proposals            → load queue via queue_manager.load_queue()
  ├── POST /api/proposals/<i>/status → update_status()
  ├── POST /api/proposals/<i>/edit   → edit_proposal_text()
  ├── POST /api/proposals/<i>/relation → relation CRUD
  ├── POST /api/proposals/<i>/sync   → apply via sync_engine.apply_proposal()
  ├── POST /api/proposals/<i>/regenerate → re-run truncated proposal via LLM (2× tokens)
  └── GET/POST /api/tree-state      → journal-tree expansion state
```

### Flow C: Sync Pipeline (background job)
```
sync_orchestrator.start_sync(callbacks, cancelled_event, limit)
  ├── creates daemon thread → _sync_thread()
  │     └── ingest_journal.run_ingest(...)        [see Flow A]
  ├── POST /api/sync/run        → start job, stream via /api/sync/output (SSE)
  ├── GET  /api/sync/status     → {'status': 'running'|'completed'|'error'|'cancelled', ...}
  ├── POST /api/sync/cancel     → sets status to 'cancelled'
  └── POST /api/sync/retry-journal → re-ingest a single failed/skipped journal
```

### Flow D: Revert (batch scope)
```
cli/revert.py:main()
  ├── state.get_last_applied_batch()   → most recent unreverted batch
  └── for each change in reverse:
        revert_relation_result(entity_id, rr, client)  → undo create/update/delete
        revert_update_entry(entry, client)             → restore previous synopsis text
        revert_new_entity_entry(entry, client)         → delete newly created entity
  └── state.mark_batch_reverted(run_id)
```

### Flow E: Revert (journal scope)
```
cli/revert.py --journal <id-or-title>   (or POST /api/revert/journal)
  ├── collect_journal_batches(journal_key)  → all unreverted batches touching this journal
  ├── revert each batch newest-first        [see Flow D mechanics]
  ├── purge_journal_proposals(journal_key) → delete that journal's queue proposals
  ├── state.unmark_journal_processed(...)  → next sync regenerates fresh proposals
  └── (web) cross-journal conflict warnings for entities touched by other unreverted batches
```

### Flow F: Reset to First
```
cli/reset_to_first.py:main(dry_run, auto_confirm)
  ├── load applied log, deduplicate by entity_name (first occurrence = oldest version)
  └── for each unique entity:
        KankaClient.update_entity_entry(kind, local_id, previous_entry)
        (preserves previous_entry_full verbatim so citations survive)
```

## Module Dependency Graph

```
config.py          ← .env (python-dotenv, os)
db.py              ← config.py (DATA_DIR), sqlite3
state.py           ← db.py (proposals/tree_state/meta/applied_batches/processed_journals)
kanka_client.py    ← config.py (KANKA_TOKEN, KANKA_CAMPAIGN_ID)
progress.py        ← stdlib only
mentions.py        ← stdlib only (regex, html.parser)
prompts.py         ← stdlib only (string constants)

providers.py       ← config.py, requests, stdlib (lmstudio/strata/gemini/opencode chat fns)
client.py (llm)    ← providers.py  (re-exports chat_json, LLMError)
synopsis_generator.py ← mentions.py, prompts.py, llm/client.py, config

ingest_journal.py    ← synopsis_generator.py, kanka_client.py, config, state, mentions, sync_events
sync_orchestrator.py ← ingest_journal.py, kanka_client.py, config (threading, job lifecycle)
sync_engine.py       ← kanka_client.py, config (apply proposals to Kanka)
sync_events.py       ← stdlib only (event constants + IngestCallbacks contract)
queue_manager.py     ← state.py, config (proposals table I/O + in-memory helpers)
review/web/          ← synopsis_generator.py, mentions.py, kanka_client.py,
                      queue_manager.py, sync_engine.py, sync_orchestrator.py, state, flask
cli/revert.py        ← kanka_client.py, state.py
cli/reset_to_first.py ← kanka_client.py, config, state.py
scripts/backfill_previous_entry_full.py ← state/config, mentions, synopsis_generator (JOURNAL_LINK_RE)
```

## Mermaid Architecture Diagram

```mermaid
graph TB
    subgraph External["External Services"]
        KANKA[Kanka API v1<br/>characters, locations,<br/>relations, journals]
        LMSTUDIO[LM Studio Server<br/>OpenAI-compatible /v1/chat/completions]
        STRATA[Strata Server<br/>local OpenAI-compatible]
        GEMINI[Google Gemini API]
        OPCODE[OpenCode Zen API<br/>opencode.ai/zen/v1]
    end

    subgraph Config["Configuration Layer"]
        CONFIG[core/config.py<br/>.env loader<br/>KANKA_TOKEN, KANKA_CAMPAIGN_ID,<br/>DATA_DIR, providers, batch limits]
    end

    subgraph DataLayer["Data Persistence — SQLite kanka_wiki_updater.db"]
        DB[core/db.py<br/>connect, init_db, reset_db,<br/>transaction, close_all]
        PROPOSALS[(proposals<br/>review queue)]
        TREETREE[(tree_state<br/>journal-tree UI state)]
        META[(meta<br/>sync cursor, schema_version)]
        APPLIED[(applied_batches<br/>audit log + revert flag)]
        PROCESSED[(processed_journals<br/>idempotency)]
        KNOWNTYPES[(known_relation_types)]
        STATE[core/state.py<br/>state API over all tables]
        DB --> PROPOSALS
        DB --> TREETREE
        DB --> META
        DB --> APPLIED
        DB --> PROCESSED
        DB --> KNOWNTYPES
    end

    subgraph Core["Core Modules"]
        CLIENT[core/kanka_client.py<br/>KankaClient<br/>HTTP wrapper, throttling]
        MENTIONS[core/mentions.py<br/>strip_html, linked_entity_ids,<br/>fuzzy_name_matches,<br/>normalize_text]
        PROGRESS[core/progress.py<br/>ProgressTracker]
        PROMPTS[core/prompts.py<br/>strict JSON templates]
    end

    subgraph LLM["LLM Integration"]
        PROVIDERS[llm/providers.py<br/>lmstudio_chat, strata_chat,<br/>gemini_chat, opencode_chat<br/>chat_json dispatcher, usage logging]
        LLMCLIENT[llm/client.py<br/>re-exports chat_json, LLMError]
    end

    subgraph SynopsisGen["Synopsis Generation"]
        SYNOPSIS[sync/synopsis_generator.py<br/>build_synopsis_proposal,<br/>regenerate_proposal, build_entity_index,<br/>JOURNAL_LINK_RE]
    end

    subgraph Pipeline["Sync Engine"]
        INGEST[sync/ingest_journal.py<br/>run_ingest, find_mentioned_entities,<br/>propose_new_entities]
        ORCHESTRATE[sync/sync_orchestrator.py<br/>start_sync, cancel_sync,<br/>get_job_status, threading]
        APPLY[sync/sync_engine.py<br/>resolve_entity, apply_proposal,<br/>relation_results + created_* recording]
        EVENTS[sync/sync_events.py<br/>event constants,<br/>IngestCallbacks contract]
    end

    subgraph Review["Review Layer"]
        WEB[review/web/<br/>Flask UI :5555<br/>New / Reviewed / Sync tabs<br/>SSE, Applied changes panel,<br/>journal revert + retry]
        QM[review/queue_manager.py<br/>load/save queue, edit/status,<br/>relation CRUD, known types]
    end

    subgraph Conflicts["Relation Support"]
        RT[sync/relation_types.py]
        DA[sync/default_attitudes.py]
    end

    subgraph Undo["Reset / Undo"]
        REVERTMODULE[cli/revert.py<br/>batch or --journal scope<br/>purge proposals + unmark journal]
        RESETFIRST[cli/reset_to_first.py<br/>nuclear undo, keeps citations<br/>--dry-run / -y]
        BACKFILL[scripts/backfill_previous_entry_full.py<br/>one-off previous_entry_full migration]
    end

    %% Config dependencies
    CLIENT --> CONFIG
    PROVIDERS --> CONFIG
    DB --> CONFIG
    LLMCLIENT -.->|re-exports| PROVIDERS

    %% Pipeline dependencies
    INGEST --> CLIENT
    INGEST --> SYNOPSIS
    INGEST --> MENTIONS
    INGEST --> STATE
    INGEST --> EVENTS
    ORCHESTRATE --> INGEST
    APPLY --> CLIENT
    APPLY --> EVENTS

    %% Synopsis + LLM
    SYNOPSIS --> LLMCLIENT
    SYNOPSIS --> PROMPTS
    SYNOPSIS --> MENTIONS

    %% Review dependencies
    WEB --> SYNOPSIS
    WEB --> CLIENT
    WEB --> QM
    WEB --> APPLY
    WEB --> ORCHESTRATE
    WEB --> STATE
    QM --> STATE

    %% Undo dependencies
    REVERTMODULE --> CLIENT
    REVERTMODULE --> STATE
    RESETFIRST --> CLIENT
    RESETFIRST --> STATE
    BACKFILL --> STATE

    %% External connections
    CLIENT --> KANKA
    PROVIDERS --> LMSTUDIO
    PROVIDERS --> STRATA
    PROVIDERS --> GEMINI
    PROVIDERS --> OPCODE

    %% Styling
    classDef external fill:#f0f0f0,stroke:#999,stroke-dasharray:5 5
    classDef core fill:#d4edda,stroke:#28a745
    classDef review fill:#cce5ff,stroke:#007bff
    classDef data fill:#fff3cd,stroke:#ffc107
    classDef llm fill:#e2d5f1,stroke:#6f42c1
    classDef pipeline fill:#d0f0f0,stroke:#0891b2
    classDef undo fill:#fee2e2,stroke:#dc2626

    class KANKA,LMSTUDIO,STRATA,GEMINI,OPCODE external
    class CLIENT,MENTIONS,PROGRESS,PROMPTS core
    class WEB,QM review
    class DB,STATE,PROPOSALS,TREETREE,META,APPLIED,PROCESSED,KNOWNTYPES data
    class PROVIDERS,LLMCLIENT llm
    class INGEST,ORCHESTRATE,APPLY,EVENTS pipeline
    class REVERTMODULE,RESETFIRST,BACKFILL undo
```

## Data Flow Summary

1. **Sync** (`ingest_journal.run_ingest()`) reads Kanka characters/locations → fetches new journals since last cursor → for each journal, finds mentioned entities (wiki links + fuzzy names) → calls LLM to propose synopsis updates and relation changes per entity → applies relation drafts locally so subsequent proposals see updated context → appends proposals to the SQLite `proposals` table and marks journals processed. Web UI triggers this via `sync_orchestrator.start_sync()` in a background thread with SSE progress streaming.

2. **Review** (`review/web/`) loads the pending queue → shows new-entity suggestions first, then diffs → human approves/rejects each via web UI → approved changes are applied via `sync_engine.apply_proposal()` directly to the Kanka API and logged as an audit batch (with `relation_results`, `created_*`, and verbatim `previous_entry_full` for full revert fidelity).

3. **Revert** (`cli/revert.py`) undoes the most recent unreverted batch — or every unreverted change from one journal (`--journal` / Sync tab Applied changes panel) — reversing relation operations in reverse order, restoring synopsis text (verbatim `previous_entry_full` when available), and deleting newly created entities. Journal-scope reverts also purge that journal's queued proposals and un-mark it as processed so the next sync regenerates it.

4. **Reset to First** (`cli/reset_to_first.py`) reads the applied log, deduplicates by entity name (first occurrence = oldest version), and PATCHes each unique entity's synopsis back to its earliest recorded `previous_entry`, preserving citation tags. Nuclear undo option.

## Key Constraints & Gotchas

- **Idempotency**: processed journal IDs (SQLite `processed_journals` table) prevent duplicate proposals on re-run
- **Memory index carry-forward**: when multiple journals mention the same entity in one sync run, each proposal's `proposed_entry` is carried forward so subsequent journals see the latest draft (not the stale Kanka copy)
- **In-fiction date sorting**: journals are sorted by their in-fiction date, not creation timestamp
- **Nothing auto-publishes**: pipeline only writes proposals; human review gates all Kanka API writes
- **Citation preservation**: applied entries record `previous_entry_full` (verbatim, with `[journal:N|...]` tags) alongside the citation-stripped `previous_entry`; revert/reset prefer the verbatim form. Legacy entries without it fall back to stripped text (wipes citations); `scripts/backfill_previous_entry_full.py` recovers chain-provable ones
- **Revert scopes**: default revert = most recent unreverted batch only; `--journal` = every unreverted change from one journal + purge + unmark. Batches applied before the revert tool existed lack sufficient detail to undo automatically
- **Rate limits**: token bucket — refill 1 request / 2.1s (`KANKA_REQUEST_INTERVAL`), burst capacity `KANKA_BURST_TOKENS` (default 10); adjust via env vars
- **Background sync jobs**: web UI runs sync in daemon threads with per-entity progress tracking and cancellation support via `sync_orchestrator`
- **Synopsis-only mode**: the default — relation extraction only runs when `GENERATE_RELATIONS=true`