# Ingest Journal Dead-Code Cleanup (L1 review findings)

## Context

An L1 review flagged six dead-code items in `kanka_wiki_updater/sync/ingest_journal.py`.
Verification against the current HEAD (`45eebdd`) shows the review was written against an
**older revision** — some findings are already resolved, and line numbers have shifted:

| # | Review claim | Verified status at HEAD |
|---|---|---|
| 1 | `started_eids` appended, never read | **Already gone** — removed in commit `1a80dbd` ("Extract _process_journal…"). No action needed. |
| 2 | Dead `not cancelled_during_journal` guard around new-entity queueing | **Still dead**, now at `ingest_journal.py:309`. `cancelled_during_journal` is initialized `False` at :278 and only set at :392 inside the mentioned-entity loop, which runs *after* the queueing block. The second guard at :402 (llm_result emission) is **live** — keep it. |
| 3 | `total_units` vestigial `+1` | **Still true**: `total_units = len(mentioned) + (1 if new_candidates else 0)` at :282; only consumer is the truthiness gate `if total_units > 0:` at :296 and `'has_units': total_units > 0` at :413. The `+1` never changes a boolean result. |
| 4 | `apply_relation_changes_locally` (:143-167) has no production caller; AGENTS.md "in-memory carry-forward" doesn't exist | **Confirmed**: only importer is `tests/test_sync/test_sync_pipeline.py:4-5` (5 tests, :270-353). No index mutation of `proposed_entry` anywhere in `run_ingest`/`_process_journal` (only reads at :294, :323). AGENTS.md:122 documents behavior that does not exist. **Decision needed: wire up vs delete** (see below). |
| 5 | `_annotate_journals` re-export with `# noqa: F401` (:65) | **Confirmed**: zero importers repo-wide (only definition/usage inside `synopsis_generator.py`). |
| 6 | Self-referential `from ..sync.relation_types import RelationTypeTracker` (:51) | **Confirmed — but bigger**: the whole `try:` relative-import block (:50-92) can *never* succeed. It imports `..sync.relation_types` (valid) then `.core` → `kanka_wiki_updater.sync.core`, which **does not exist** (sync/ has no `core/`), so every package import falls through to the absolute-import `except` branch. When run as `__main__` (no package), relative imports fail too. The `try` block is dead weight in all execution contexts. |

## Approach

- Delete the dead guard at :309, simplify `total_units` to a boolean.
- Drop the `_annotate_journals` re-export.
- Collapse the `try/except ImportError` dual-import into the absolute-import block only
  (this subsumes finding #6 — no `..sync.relation_types` left to fix).
- For #4: **user chose delete** — remove function + tests, rewrite the AGENTS.md bullet to describe actual behavior (known-names accumulation only; no `proposed_entry` carry-forward).
- **User chose** to collapse the try/except import block to absolute imports only.

## Files to modify

- `kanka_wiki_updater/sync/ingest_journal.py` — all code changes
- `tests/test_sync/test_sync_pipeline.py` — remove `apply_relation_changes_locally` import + tests (if delete path chosen)
- `AGENTS.md` — fix/remove the carry-forward bullet (line 122)
- Possibly `tests/test_sync/test_process_journal.py`, `tests/test_sync/test_cancel_proposal_rollback.py` — only if they assert on removed behavior (checked: they don't touch the :309 guard directly, but will re-run to confirm)

## Reuse

- No new code expected; pure deletion/simplification.
- `sync_events.merge_callbacks` / `IngestCallbacks` untouched.

## Steps

- [x] Decide #4 — user chose: delete function + fix docs
- [x] Remove dead `not cancelled_during_journal` condition at ingest_journal.py:309 (keep the live guard at :402)
- [x] Replace `total_units` with `has_units = bool(mentioned) or bool(new_candidates)`; use at the display gate and in the return dict
- [x] Delete `_annotate_journals` from the import list
- [x] Collapse try/except import block to absolute imports only (removes `..sync.relation_types` self-reference; also drop the stray `# noqa: F401` on the fallback synopsis import — those names are all used in-module, so the noqa is a copy-paste leftover)
- [x] Remove `apply_relation_changes_locally` (ingest_journal.py:143-167), its import (test_sync_pipeline.py:4-5) and its 5 tests (:270-353)
- [x] Rewrite AGENTS.md:122 carry-forward bullet: actual behavior = `known_names` accumulates new-entity names across journals in a run (prevents re-proposing); `proposed_entry` is NOT carried into the index — each journal's synopsis is generated against the original Kanka text
- [x] `ruff check .` + `ruff format .` + `pytest`

## Verification

- `ruff check .` clean (no unused imports / noqa warnings)
- `pytest tests/test_sync/ -v` then full `pytest`
- `python -m kanka_wiki_updater.review.web` imports fine (smoke: app factory)
- Grep: no references to `apply_relation_changes_locally`, `_annotate_journals` re-export, or `..sync.relation_types` remain

## Decisions (resolved)

1. **#4**: delete `apply_relation_changes_locally` + tests; fix AGENTS.md docs. No behavior change.
2. **Imports**: collapse try/except to absolute imports only.