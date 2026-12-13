# H6 — Delete dead `relation_conflicts.py` module and correct docs

## Context

Review finding H6: `kanka_wiki_updater/sync/relation_conflicts.py` (202 lines) is imported only by its own test (`tests/test_sync/test_relation_conflicts.py:6`). None of `apply_resolutions`, `resolve_creates_to_updates`, `detect_cross_proposal_conflicts`, `detect_unknown_types` is called from the pipeline; `_get_tracker` (`relation_conflicts.py:9-13`) is unused even internally. Meanwhile AGENTS.md (lines 81, 107) and ARCHITECTURE.md (lines 108-109, 242, 312, 404) describe it as an active pipeline stage.

**History (why it's dead):**
- `48d8f96` integrated `apply_resolutions` end-of-run into the sync pipeline.
- `25ab4eb` ("remove relations from pipeline") deliberately pulled relation editing out of ingest; the integration was removed with it.
- Relations later returned to the pipeline with *different*, partial conflict handling: unknown-type validation lives in `synopsis_generator.py:720-727,765-774` (tracker + `similar_types`, re-applied on every `queue_manager.load_queue()` at `queue_manager.py:62-73`), and a reverse-direction duplicate check lives in `sync_engine.py:557-575`. The old module was orphaned; docs were never corrected.

**Decision (user, 2026-12-13):** Delete the module + tests entirely and correct the docs. Strictly H6 scope — do NOT touch `has_reverse_same_type` (finding M2) or the dead carry-forward helper `apply_relation_changes_locally` (`ingest_journal.py:143`, also test-only; separate finding). No wiring, no UI changes.

**Accepted consequences (deliberate):**
- Same-direction duplicate creates still surface as apply-time 409 errors from Kanka (`sync_engine.py:604-618` error message already says "a relation already exists…").
- `update` proposals with a changed label still silently overwrite at apply time; cross-proposal duplicate pairs still 409 at apply time. These are the current, accepted conflict signals.
- `detect_unknown_types` coverage is not lost — the tracker validation in `synopsis_generator` already does this job.

## Approach

Pure deletion + doc correction. No production code imports the module, so removal cannot break runtime behavior; the only code-level risk is the test file itself, which is deleted with it.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/sync/relation_conflicts.py` | **DELETE** |
| `tests/test_sync/test_relation_conflicts.py` | **DELETE** (sole importer) |
| `AGENTS.md` | Remove 2 references |
| `ARCHITECTURE.md` | Remove 5 references |

`docs/plans/archive/*` mentions are historical records — leave untouched. `README.md`, `pyproject.toml`, `sync/__init__.py` have no references (verified by grep).

## Reuse

Nothing to reuse — this is a removal. Verified-safe facts:
- No production importer: `grep -rn "relation_conflicts\|apply_resolutions\|resolve_creates_to_updates\|detect_cross_proposal\|detect_unknown_types"` over `kanka_wiki_updater/`, `tests/`, `pyproject.toml`, `README.md` hits only the module, its test, and archived plans.
- Mermaid diagram: the `RC[sync/relation_conflicts.py]` node (`ARCHITECTURE.md:312`) has zero edges (verified); the enclosing `Conflicts["Relation Support"]` subgraph keeps `RT` + `DA` and stays valid.

## Steps

- [x] 1. `git rm kanka_wiki_updater/sync/relation_conflicts.py tests/test_sync/test_relation_conflicts.py`
- [x] 2. **AGENTS.md** — remove the package-tree line `│   ├── relation_conflicts.py    # Detect/resolve conflicts in proposed relations` (line 81) and the module-table row `` | `sync/relation_conflicts.py` | Detect/resolve conflicts in proposed relations | `` (line 107).
- [x] 3. **ARCHITECTURE.md** §13 — change heading to `### 13. Relation Support — `sync/relation_types.py`, `sync/default_attitudes.py`` and delete the `relation_conflicts.py` bullet (line 109).
- [x] 4. **ARCHITECTURE.md** dependency list — delete the line `relation_conflicts.py ← stdlib only (conflict detection/resolution)` (line 242).
- [x] 5. **ARCHITECTURE.md** mermaid — delete the node line `RC[sync/relation_conflicts.py]` (line 312) from the `Conflicts` subgraph (no edges reference it).
- [x] 6. **ARCHITECTURE.md** invariants list — delete the bullet `- **Relation conflict detection**: relation_conflicts.py detects label mismatches …` (line 404).
- [x] 7. Verify: `grep -rn relation_conflicts` over tracked files shows only `docs/plans/archive/*` hits.
- [x] 8. `pytest` (full suite) and `ruff check .` — expect green; the deleted test file was the module's only consumer.
- [ ] 9. On ship: move this plan to `docs/plans/archive/` (same filename) per project convention.

## Verification

- `pytest` — full suite passes (no dangling imports; nothing else referenced the module).
- `ruff check .` — clean.
- `grep -rn "relation_conflicts\|apply_resolutions" kanka_wiki_updater/ tests/ AGENTS.md ARCHITECTURE.md README.md` — zero hits.
- Optional manual: `python -m kanka_wiki_updater.review.web` still starts (sanity that no import chain broke).