# L2 Stale/Misleading Documentation Cleanup

## Context

An L2 review pass flagged four stale/misleading documentation issues. Each was
verified against the **current** code (the report's line numbers predate the
M-series refactors — `523fdea` entity_match consolidation, `628a84b`
apply_proposal phase split, `93d38f0` dead-code removal). Result: **two items
are already fixed, two remain**, plus same-category stale references found
during verification.

**User decisions:** inline `propose_update` (item 3), and sweep all additional
stale references (decision B = yes).

### Item-by-item verification

| # | Reported issue | Status | Evidence |
|---|---|---|---|
| 1 | `resolve_entity` docstring says "Check *entity_index_override*" (`sync_engine.py:113-115`) | **Already fixed** | `resolve_entity` no longer exists in `sync_engine.py`; consolidated into `core/entity_match.resolve_entity_name` (`523fdea`), whose docstring (`entity_match.py:150-175`) accurately describes `entity_index_cache`. Zero matches for `entity_index_override` / `override_map` in the package. |
| 2 | `synopsis_generator.py:20-22` claims review web imports `_annotate_journals` | **Still stale → fix** | Module docstring (now `synopsis_generator.py:20-26`) still names `_annotate_journals` under "Internals shared with review_web". The web UI only imports `build_synopsis_proposal` (`review/web/__init__.py:1138`, called `:1191`). `_annotate_journals` (`synopsis_generator.py:69`) is internal-only (used `:238`); no test references it. |
| 3 | `propose_update` docstring "Keeps sync_pipeline's call site unchanged" | **Still stale → inline** | Pure pass-through (`synopsis_generator.py:788-801`), identical signature to `build_synopsis_proposal` (which only adds unused-optional `max_tokens`). One production caller: `ingest_journal.py:277` (import `:52-59`). Stale docs in 4 spots: module docstring `:11-13`, section comment `:784`, function docstring `:789-793`, `build_synopsis_proposal` docstring `:636-637`. |
| 4 | Override-map mechanism provably dead (`sync_engine.py:321-322`) | **Already fixed** | `override_map` gone entirely; replaced by insert-on-create: `_register_created_entity` (`review/web/__init__.py:127+`) inserts created entities into the shared `(index, name_map)` cache (TTL 300 s, invalidated on revert), called after each apply (`:305-307`). The `apply_proposal` docstring claim "approved new entities become valid relation targets within the same batch" is now **true via this path**. |

## Approach

1. **Item 2** — rewrite the `synopsis_generator.py` module docstring: drop the
   `_annotate_journals` / "Internals shared with review_web" claim; state that
   the review web imports `build_synopsis_proposal()`.
2. **Item 3** — inline `propose_update`: delete the wrapper, switch
   `ingest_journal.py` to `build_synopsis_proposal` directly, mechanically
   rename all test references + mock sites, update root docs.
3. **Sweep** — fix the remaining stale `sync_pipeline` references (docstrings,
   comments, two user-facing strings).
4. **Items 1 & 4** — no action; already fixed by the M-series refactors (the
   one-line "Both functions" leftover in the `sync_engine.py` module docstring
   is covered by the sweep).

Out of scope: renaming test files (`test_sync_pipeline*.py`), historical
mentions in `docs/plans/archive/` and gitignored `.docs/` scratch.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/sync/synopsis_generator.py` | Rewrite module docstring (item 2 + drop `propose_update` bullet); delete `propose_update` wrapper `:783-801` + section comment; fix `build_synopsis_proposal` docstring `:636-637`; sweep `:116` comment and `:1029` user-facing error |
| `kanka_wiki_updater/sync/ingest_journal.py` | Import `:52-59` + call `:277` → `build_synopsis_proposal`; docstring `:210`; drop stale "(extracted from sync_pipeline.py…)" comment `:80` |
| `kanka_wiki_updater/sync/sync_engine.py` | Module docstring `:12-15`: "Both functions take…" → single-entry-point wording for `apply_proposal` |
| `kanka_wiki_updater/core/progress.py` | Module docstring `:1`: "sync_pipeline journal processing" → "sync journal processing" |
| `kanka_wiki_updater/core/mentions.py` | Docstring `:373`: "same shape sync_pipeline.py builds" → "same shape `build_entity_index()` produces" (more accurate) |
| `kanka_wiki_updater/cli/revert.py` | User-facing note `:403`: "re-running sync_pipeline won't regenerate…" → "re-running the sync won't regenerate…" |
| `tests/test_sync/test_sync_pipeline.py` | ~25 `propose_update` imports/calls → `build_synopsis_proposal` (incl. local imports `:1317, :1344, :1371`) |
| `tests/test_sync/test_sync_pipeline_main.py` | `:149-169`: same rename |
| `tests/test_sync/test_process_journal.py` `:74`, `test_ingest_callbacks.py` `:817`, `test_cancel_proposal_rollback.py` `:50, :199` | Mock sites: `patch.object(ij, 'propose_update', …)` → `patch.object(ij, 'build_synopsis_proposal', …)` (works via the new import name in `ingest_journal`'s namespace) |
| `README.md` | `:131`: "`propose_update`'s output" → reworded (e.g. "the sync proposals' output") |
| `AGENTS.md` | `:107`: drop "`propose_update()`" from exports list |
| `ARCHITECTURE.md` | `:68` (wrapper description), `:83` (pipeline step), `:157` (call in flow), `:295` (mermaid node label) → `build_synopsis_proposal` |

## Reuse

Nothing new — documentation/refactor-only. `build_synopsis_proposal` already
has the exact signature `ingest_journal.py` needs (`relation_tracker` kwarg
matches); no behavior change.

## Steps

- [x] 1. `synopsis_generator.py` module docstring: remove `_annotate_journals` "shared with review_web" section and the `propose_update` bullet; document `build_synopsis_proposal()` as the shared entry for ingest + review-web regenerate (item 2).
- [x] 2. Delete `propose_update` wrapper + section comment (`:783-801`); fix `build_synopsis_proposal` docstring `:636-637` to name `ingest_journal` / review-web regenerate instead of `sync_pipeline.propose_update()` (item 3).
- [x] 3. `ingest_journal.py`: swap import + call site to `build_synopsis_proposal`; fix `:210` docstring; clean stale `:80` comment.
- [x] 4. Sweep: `sync_engine.py:12-15` ("Both functions"), `progress.py:1`, `mentions.py:373`, `revert.py:403`, `synopsis_generator.py:116` + `:1029`.
- [x] 5. Tests: mechanical rename in the 5 test files listed above (imports, calls, `patch.object` targets).
- [x] 6. Root docs: `README.md:131`, `AGENTS.md:107`, `ARCHITECTURE.md:68/83/157/295`.
- [x] 7. `ruff check . --fix && ruff format .` (import-order fixes after the rename).
- [x] 8. Full `pytest` run.

## Verification

- `ruff check .` clean.
- `pytest` — all green (esp. `tests/test_sync/`, which exercises the synopsis pipeline and the three mock sites).
- `grep -rn "sync_pipeline\|propose_update\|entity_index_override\|override_map" kanka_wiki_updater/ tests/ README.md AGENTS.md ARCHITECTURE.md` — no unintended hits remain (test *file names* `test_sync_pipeline*.py` and archived plans intentionally excluded).
- Manual spot-check of the two reworded user-facing strings: CLI revert completion note, and the regenerate error path (`review/web` regenerate on a proposal missing `entity_local_id`).
