# S-N2 + S-N1: Proposal schema & tracker explicit DB paths

Audit: `.docs/maintainability-audit-2026-12-14.md` — the two remaining P1 sync
findings, done together (audit: "they touch the same sync boundary").

## Context

**S-N2 — proposal dict is a stringly-typed schema with no validation.**
Every producer/consumer pair agrees on keys by convention only:
- Underscore keys `_llm_error`, `_journal_id`, `_source_journal_url`,
  `_type_status` (on relation_changes), `_info_loss_warning`, `_no_proposal`
  flow producer → SQLite JSON → web/revert by convention.
- `build_synopsis_proposal` (`sync/synopsis_generator.py:648`) has a
  three-state return union — `None` | `{'_llm_error': str}` | full proposal —
  consumed by duck-typed `isinstance(proposal, dict) and '_llm_error' in proposal`
  checks in `ingest_journal.py:281-312`, `synopsis_generator.py:1046-1051`
  (`regenerate_skipped_entity`), and `synopsis_generator.py:1189-1191`
  (`_regenerate_update`).
- The apply-time mutation contract (`sync_engine.apply_proposal` docstring) —
  writes `created_local_id`/`created_kind`/`created_entity_id`/`relation_results`
  back onto the proposal in place — is comments only; the carry-over list is a
  hand-copied tuple at `review/web/routes_review.py:84`.
- Proposal construction is duplicated: new-entity literal at
  `ingest_journal.py:163-178`, LLM-error stub literal at `ingest_journal.py:291-308`,
  full update proposal inline in `build_synopsis_proposal` return (`:779-796`).

**S-N1 / old M8 — `RelationTypeTracker` retargets the DB by mutating global
`config.DATA_DIR`.** `relation_types.py:_with_data_dir/_restore_data_dir`
(:218-238) swap `config.DATA_DIR`, then `core_db.close_all()` on restore.
Thread-unsafe under Flask threads + background sync jobs (a restore closes
connections another thread may rely on, and the swap races with any concurrent
DB user). Compounded by `load()` swallowing all errors (`except Exception: pass`)
and `ensure_seeded` (:440-455) poking tracker privates.

Outcome: explicit-path DB access for the tracker; a named, validated proposal
schema with single constructors.

## Approach

### S-N1 — explicit-path support in `core.db` (do first; independent)

1. `core/db.py` gains an optional path on every entry point (default `None` →
   today's `config.DATA_DIR` behavior, fully backward compatible):
   - `db_path(data_dir: str | None = None) -> str` — resolves from
     `config.DATA_DIR` when `None`; keeps the `makedirs` side effect (needed:
     `test_save_creates_directory` relies on it).
   - `connect(path=None)`, `init_db(path=None)`, `transaction(path=None)` →
     `_connection_manager(path=None)`. The thread-local pool is already keyed
     by resolved path, so multiple DBs per thread already work.
2. `sync/relation_types.py`:
   - Delete `_with_data_dir` / `_restore_data_dir`; no more `config.DATA_DIR`
     mutation, no more `close_all()` on restore.
   - Module-level helper `tracker_db_path(data_dir: str | None = None) -> str`
     (uses `core.db.db_path(data_dir)`); the tracker's `_db_path()` delegates
     to it. `load()`/`save()`/`ensure_seeded()` all pass the explicit path —
     `ensure_seeded` stops touching tracker privates entirely.
   - `load()` logs failures via a module `logging.getLogger(__name__)`
     (`logger.warning`) instead of silent `pass`; also converts the
     `load_from_client` stderr print (:417, M13 residue in this file) to the
     logger — one line, same file.
   - Public API (`RelationTypeTracker(data_dir=...)`, `load/save/add_type/...`,
     `ensure_seeded(data_dir)`) unchanged — all production callers
     (`queue_manager._get_tracker`, `ingest_journal.py:427,535`,
     `synopsis_generator.py:1039`) call with no args and are untouched.

### S-N2 — `Proposal` TypedDict schema + single constructors

**TypedDict, not dataclass** (audit allows either): proposals round-trip as
JSON through SQLite (`state.load_queue/save_queue`), the web UI edits arbitrary
keys, revert tooling reads apply-time-mutated keys, and ~all tests build literal
dicts. A dataclass would force serialization plumbing everywhere for no gain;
a `total=False` TypedDict makes the convention explicit at zero runtime cost —
dicts stay the wire format.

New module `kanka_wiki_updater/sync/proposals.py` (imports the existing
`PROPOSAL_TYPE_*`/`PROPOSAL_STATUS_*` constants from `sync/sync_events.py`):

- `RelationChange(TypedDict, total=False)` — `action`, `target_name`,
  `relation`, `attitude`, `attitude_delta`, `reason`, `owner_name`,
  `similar_types`, `_type_status`.
- `Proposal(TypedDict, total=False)` — union of update + new-entity +
  apply-result keys: `proposal_type`, `entity_id`, `entity_kind`,
  `entity_local_id`, `entity_name`, `suggested_type`, `draft_entry`, `reason`,
  `source_journal`, `_journal_id`, `_source_journal_url`, `previous_entry`,
  `previous_entry_full`, `proposed_entry`, `change_summary`,
  `relation_changes: list[RelationChange]`, `uncertain`, `truncated`,
  `_info_loss_warning`, `status`, `_llm_error`, `created_local_id`,
  `created_kind`, `created_entity_id`, `relation_results`.
- `LLMErrorStub(TypedDict)` — `{'_llm_error': str}` as a *named* type; the
  three-state union becomes `Proposal | LLMErrorStub | None`. Runtime behavior
  unchanged (still a dict); the duck-typing gets one shared helper
  `is_llm_error_stub(x) -> bool`.
- `APPLY_RESULT_KEYS = ('created_local_id', 'created_kind', 'created_entity_id',
  'relation_results')` — single source for the `routes_review.py:84`
  carry-over tuple and the `apply_proposal` mutation contract.
- Constructors:
  - `make_new_entity_proposal(*, name, suggested_type, draft_entry, reason,
    journal) -> Proposal` — migrates `ingest_journal.py:163-178`.
  - `make_error_proposal(*, entity_id, entity_kind, entity_local_id,
    entity_name, journal, error) -> Proposal` — migrates the stub literal at
    `ingest_journal.py:291-308`.
  - `build_synopsis_proposal` stays in place (its return annotation becomes
    `Proposal | LLMErrorStub | None`); it remains the update-proposal
    constructor.
- `validate_proposal(proposal) -> list[str]` — per-type required-key check
  (`update`: `entity_id`, `entity_local_id`, `proposed_entry` present;
  `new_entity`: `entity_name`, `suggested_type`, `draft_entry` present;
  unknown type → error). Wired into `sync_engine.apply_proposal`'s existing
  guard (which already rejects `_llm_error` / empty `proposed_entry`
  synchronously): the guard keeps its semantics, gains schema validation, and
  still returns the structured `{'ok': False, 'message': ...}` — no raises.

Producer/consumer migration (surgical, not a wholesale annotation sweep):
- `ingest_journal.py`: both literals → constructors; stub detection →
  `is_llm_error_stub`.
- `synopsis_generator.py`: return annotation on `build_synopsis_proposal`;
  stub branches in `regenerate_skipped_entity` (:1046) and `_regenerate_update`
  (:1189) → `is_llm_error_stub`; `_validate_relation_changes` output annotated
  `list[RelationChange]`.
- `relation_types.py`: `enrich_proposals` annotation references the schema.
- `sync_engine.apply_proposal(client, proposal: Proposal, ...)` — guard uses
  `validate_proposal`; mutation-contract docstring references
  `APPLY_RESULT_KEYS`.
- `routes_review.py:84` carry-over tuple → `APPLY_RESULT_KEYS`.
- **Out of scope (deliberate):** `cli/revert.py` annotations (reads
  apply-result keys defensively with `.get()` already); `_no_proposal`
  sentinel (llm_result *callback payload*, never queued); `core/state.py`
  stays the dumb JSON layer; full per-key constant usage at every consumer
  (the TypedDict + constructors remove the convention risk where proposals are
  *created* and *validated*; annotating every `.get()` call site is churn).

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/core/db.py` | optional `path`/`data_dir` on `db_path`, `connect`, `init_db`, `transaction`, `_connection_manager` |
| `kanka_wiki_updater/sync/relation_types.py` | delete DATA_DIR swap/restore; explicit paths; module logger; `ensure_seeded` public API only |
| `kanka_wiki_updater/sync/proposals.py` | **new** — TypedDicts, `LLMErrorStub`, `is_llm_error_stub`, `APPLY_RESULT_KEYS`, 2 constructors, `validate_proposal` |
| `kanka_wiki_updater/sync/ingest_journal.py` | literals → constructors; stub check → helper |
| `kanka_wiki_updater/sync/synopsis_generator.py` | annotations; stub branches → helper |
| `kanka_wiki_updater/sync/sync_engine.py` | guard → `validate_proposal`; `proposal: Proposal` |
| `kanka_wiki_updater/review/web/routes_review.py` | carry-over tuple → `APPLY_RESULT_KEYS` |
| `kanka_wiki_updater/review/queue_manager.py` | docstring pointer to schema (no code change) |
| `tests/test_core/test_db_paths.py` | **new** — explicit-path connect/init_db/transaction, pool isolation |
| `tests/test_sync/test_relation_types.py` | DATA_DIR-untouched test; two-tracker isolation test; `load()` logs on corrupt DB (caplog) |
| `tests/test_sync/test_proposals.py` | **new** — constructors, stub flow, validate, queue round-trip |
| `AGENTS.md` | package-layout row for `sync/proposals.py` |

## Reuse

- `sync/sync_events.py` — `PROPOSAL_TYPE_UPDATE`/`NEW_ENTITY`,
  `PROPOSAL_STATUS_PENDING` (proposals.py imports these).
- `sync_engine.apply_proposal` guard (`:530-553`) — extend, don't replace.
- `relation_types.RelationTypeTracker._db_path()` — delegate to new helper,
  keep method.
- `core/db.py` thread-local pool — already keyed by resolved path; no pool
  changes needed.
- `tests/conftest.py::state_db` / `test_relation_types.py::rt_db` fixtures —
  pattern for the new DB-path tests.

## Steps

1. **S-N1 db layer**: add optional-path params to `core/db.py` (+
   `tests/test_core/test_db_paths.py`). Run `pytest tests/test_core` — all
   existing behavior must be untouched (defaults).
2. **S-N1 tracker**: rewire `relation_types.py` (explicit paths, logger,
   `ensure_seeded` cleanup). Update `tests/test_sync/test_relation_types.py`
   (add the three new tests; existing ones must pass unmodified where possible).
3. **S-N1 verification**: `ruff check . --fix && ruff format . && pytest`.
4. **S-N2 schema module**: create `sync/proposals.py` (TypedDicts, stub type +
   helper, `APPLY_RESULT_KEYS`, constructors, `validate_proposal`) +
   `tests/test_sync/test_proposals.py` (constructor/validate/stub cases first,
   consumer tests added in step 5-6).
5. **S-N2 producers**: migrate `ingest_journal.py` literals → constructors;
   `synopsis_generator.py` annotations + stub-branch helpers. Extend
   `test_proposals.py`: `_process_journal` LLM-error path queues a full error
   proposal; `regenerate_skipped_entity`/`_regenerate_update` stub branches.
6. **S-N2 consumers**: `sync_engine` guard → `validate_proposal` (+ test:
   malformed proposal rejected with structured message); `routes_review`
   carry-over → `APPLY_RESULT_KEYS` (+ test that the constant matches the
   contract); queue round-trip test (append → load preserves internal keys).
7. **Final verification**: `ruff check . --fix && ruff format .`; full
   `pytest`; gitnexus `impact` on edited symbols before each edit batch and
   `detect_changes()` before commit (AGENTS.md).
8. **Docs**: AGENTS.md package-layout row; move this plan to
   `docs/plans/archive/` when shipped (commit step only on user request).

## Verification

- `pytest` full suite green (baseline: 852 passed, 17 skipped).
- New tests: explicit-path DB isolation; tracker never mutates
  `config.DATA_DIR`; `load()` logs on corrupt DB; proposal constructors carry
  all required keys; `validate_proposal` rejects malformed update/new-entity;
  `apply_proposal` rejects schema-invalid proposals without API calls; error
  stub still queues end-to-end through `_process_journal` (existing
  `test_ingest_journal*` tests must stay green — behavior-preserving).
- Manual smoke (optional): web UI load → relation-type autocomplete still
  enriched (`_type_status`), regenerate a stub proposal, apply guard still
  blocks `_llm_error` stubs.