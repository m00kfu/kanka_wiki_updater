# Audit follow-ups: items 12–16 (web/revert hygiene cluster)

## Context

Follow-up cluster to the audit series. Items 5–9 shipped in `c1534ef`; the remaining audit list (10–16) was triaged against current HEAD.

**Verified already shipped — no work needed:**

- **Item 10** (`add_known_relation_type` lying `True`): fixed in `45efa27` — the body now returns `False` for empty/whitespace labels (`review/queue_manager.py:262-263`); commit message explicitly cites "item 10".
- **Item 11** (`_get_tracker` swallowing seeding errors): fixed in `45efa27` — the wrapper now logs `logger.warning('queue_manager: tracker seeding/load failed; starting fresh: %s', e)` before falling back (`review/queue_manager.py:44-48`).

Remaining: **12, 13, 14, 15** (code) and **16** (doc note only).

## Approach

### Item 12 — request-valid status set defined once

The request-level review statuses (`approved_all`, `approved_synopsis_only`, `rejected`) are spelled out twice:

- `review/queue_manager.py:151` — `valid = {...}` in `update_status()`
- `review/web/routes_review.py:53` — `valid_statuses = (...)`, plus the apply-vs-reject branch at `routes_review.py:58` (`status_value in ('approved_all', 'approved_synopsis_only')`)

`sync/sync_events.py` already owns the stored-status constants (`PROPOSAL_STATUSES`); add the request-level contract beside it:

```python
REVIEW_STATUS_APPROVED_ALL = 'approved_all'
REVIEW_STATUS_APPROVED_SYNOPSIS_ONLY = 'approved_synopsis_only'
REVIEW_STATUS_REJECTED = 'rejected'
REVIEW_STATUSES = (REVIEW_STATUS_APPROVED_ALL, REVIEW_STATUS_APPROVED_SYNOPSIS_ONLY, REVIEW_STATUS_REJECTED)
APPLY_REVIEW_STATUSES = (REVIEW_STATUS_APPROVED_ALL, REVIEW_STATUS_APPROVED_SYNOPSIS_ONLY)
```

Both call sites import from `sync_events` (already imported in both modules). `queue_manager.update_status()` keeps its request→stored mapping logic but validates against `REVIEW_STATUSES`; `routes_review.py` validates against `REVIEW_STATUSES` and branches on `APPLY_REVIEW_STATUSES`.

### Item 13 — drop `_DELETE_MAP` from `cli/revert.py`

`cli/revert.py:315-321` is the last local kind→endpoint mapping. Add a generic delete to `core/kanka_client.py` next to the per-kind methods (`kanka_client.py:353-371`), resolving through the existing single-home mapping:

```python
def delete_entity(self, kind, local_id):
    """Delete an entity of any kind; raises KankaError for unknown kinds."""
    return self._delete_entity(endpoint_for_kind(kind), local_id)
```

(`endpoint_for_kind`, `kanka_client.py:67`, already accepts singular/plural and AmE/BrE spellings — a superset of the old dict's four singular keys.) Keep the per-kind `delete_*` methods (public API, covered by `tests/test_core/test_kanka_client.py:245-256`); optionally have them delegate to `delete_entity(kind, ...)` to remove the remaining endpoint-string duplication — low-risk, same behavior.

`revert_new_entity_entry` (`cli/revert.py:301+`) calls `client.delete_entity(kind, local_id)` inside `try/except KankaError`, preserving the existing yellow "Unknown entity kind …" message. The `if not local_id or not kind` guard stays.

Chosen over a `delete_method_for_kind()` name-resolver because it removes the `getattr` seam entirely; the audit's "(or a sibling)" leaves this open.

### Item 14 — structured revert warnings (kill the `'!'`-prefix scan)

`review/web/routes_revert.py:44` recovers warnings by scanning captured stdout lines for a `'!'` prefix — a stringly-typed seam. The revert core already captures per-entry stdout into `results[].messages` (`cli/revert.py:160-190`); warnings are printed at five sites:

- `revert_relation_result` (~255-261 "Couldn't find the relation … to remove", `:267` "… to restore")
- `revert_update_entry` (`:291` "Skipping synopsis restore: unknown entity kind")
- `revert_new_entity_entry` (~305 "No record of this entity's Kanka ID", ~325 "Unknown entity kind")
- `revert_journal` exception path (`:181` `err = f'! Failed to revert this entry: {e}'`)

Thread an optional `warnings: list | None` parameter through `_revert_entry(entry, client, warnings)`, `revert_update_entry`, `revert_relation_result`, `revert_new_entity_entry`. Each warning site appends the plain message (no `'!'`) when *warnings* is not None **and still prints** as today — CLI mode passes `None` (output unchanged), collect mode passes a per-entry list.

`revert_journal` result items gain a `'warnings'` key (exception path appends there too); update the `revert_journal` docstring result schema (`cli/revert.py:143`). `messages` stays as-is (captured output, still used by tests/UI logging). Route becomes:

```python
result['warnings'] = [w for r in result['results'] for w in r.get('warnings', [])]
```

Frontend contract unchanged (`static/js/app.js:861` consumes `result.warnings`).

### Item 15 — web-layer stderr → logging

The P2 hygiene pass (`3ce2186`) covered `sync/` but not the web layer. Two remaining raw stderr prints:

- `review/web/routes_review.py:189-192` (regenerate route): `print(f'[REGEN] ERROR loading queue: {e}', file=sys.stderr)` + `traceback.print_exc(file=sys.stderr)` → `logger.exception('REGEN: error loading queue: %s', e)` (exception includes the traceback). Drop the local `import traceback` and the module `import sys` (its only uses are these two lines).
- `review/web/routes_meta.py:26` (entity autocomplete): `print(f'[ENTITIES] Skipping {kind}: {exc}', file=sys.stderr)` → `logger.warning('Skipping entity kind %s: %s', kind, exc)`; drop `import sys`.

Add `logger = logging.getLogger(__name__)` to both modules (matches `queue_manager.py` and the `sync/` modules). The `KANKA_DEBUG`-gated `_debug` helpers stay — they're gated debug output, not error hygiene.

### Item 16 — SSE frame-buffer note (doc only, no behavior change)

`review/web/sse.py` keeps `deque(maxlen=500)` per job at three sites (`:63` append, `:92` attach_buffer, `:106` stream start): oldest frames drop silently on overflow, and a reconnecting client gets a full buffer replay plus progress replay. Acceptable for a localhost single-user tool. Add a short note to the module docstring recording the tradeoff and that growth (multiple users / long jobs) would need a cursor-based event log. No code change.

## Files to modify

- `kanka_wiki_updater/sync/sync_events.py` — request-status constants (item 12)
- `kanka_wiki_updater/review/queue_manager.py` — use constants in `update_status` (item 12)
- `kanka_wiki_updater/review/web/routes_review.py` — constants + stderr→logging (items 12, 15)
- `kanka_wiki_updater/review/web/routes_meta.py` — stderr→logging (item 15)
- `kanka_wiki_updater/core/kanka_client.py` — `delete_entity` (item 13)
- `kanka_wiki_updater/cli/revert.py` — drop `_DELETE_MAP`, warnings threading (items 13, 14)
- `kanka_wiki_updater/review/web/routes_revert.py` — structured warnings (item 14)
- `kanka_wiki_updater/review/web/sse.py` — docstring note (item 16)
- Tests: `tests/test_cli/test_revert.py`, `tests/test_core/test_kanka_client.py`, `tests/test_review/test_review_web.py` (assertions below)

## Reuse

- `endpoint_for_kind` + `_ENTRY_KINDS` (`core/kanka_client.py:42,67`) — single-home kind mapping; `delete_entity` composes on it.
- `KankaError` (`core/kanka_client.py`) — unknown-kind failure shape already used by `endpoint_for_kind`.
- `PROPOSAL_STATUSES` pattern in `sync/sync_events.py` — model for the new request-status constants.
- `logging.getLogger(__name__)` pattern from `sync/ingest_journal.py`, `sync/sync_orchestrator.py`, `review/queue_manager.py` (shipped in `3ce2186`).
- Structured `warnings` list precedent: `sync_engine` apply results already return `warnings` (`tests/test_sync/test_sync_engine_refactor.py:86`) — item 14 mirrors that shape in the revert core.

## Steps

- [x] Run GitNexus `impact` (upstream) on `update_status`, `revert_new_entity_entry`, `revert_relation_result`, `revert_update_entry`, `revert_journal`, `_revert_entry`, `delete_character`/`delete_location`/`delete_organization`/`delete_creature`, `revert_journal_route` before editing; report blast radius (expect: review web routes + CLI + tests only).
- [x] Item 12: add request-status constants to `sync_events.py`; rewire `queue_manager.update_status` and `routes_review.py:53,58`.
- [x] Item 13: add `KankaClient.delete_entity`; (optional) delegate per-kind `delete_*` to it; rewire `revert_new_entity_entry`; delete `_DELETE_MAP`.
- [x] Item 14: thread `warnings` through the revert core; add `'warnings'` to result items + docstring; simplify `routes_revert.py:44`.
- [x] Item 15: convert the two stderr sites to `logging`; remove dead `sys`/`traceback` imports.
- [x] Item 16: add the buffer tradeoff note to `sse.py`'s module docstring.
- [x] Update tests:
  - `tests/test_cli/test_revert.py:214,229,~245` — assert `client.delete_entity.assert_called_once_with('<kind>', <id>)` instead of per-kind method names.
  - New: `delete_entity` unknown kind raises `KankaError` (`tests/test_core/test_kanka_client.py`, alongside the existing `endpoint_for_kind` unknown-kind tests at :574,:601,:632).
  - New: revert warning capture — an entry whose relation is already gone yields a `warnings` entry in collect mode, and CLI mode still prints (extend `TestRevertJournal` / `test_collect_captures_messages_per_entry` neighborhood, `tests/test_cli/test_revert.py:462`).
  - Optional: `caplog` assertions for the two logging conversions (regenerate 500 path, entity-autocomplete skip path).
- [x] `ruff check . --fix && ruff format .`
- [x] `pytest` (baseline: 886 passed / 17 skipped).
- [x] Run GitNexus `detect_changes()` (compare vs default branch) to confirm only expected symbols/flows touched.
- [ ] Ship as one commit ("Audit follow-ups: items 12–16"); move this plan to `docs/plans/archive/` in the same commit per repo convention.

## Verification

- `ruff check .` clean; full `pytest` green.
- Manual smoke: `python -m kanka_wiki_updater.review.web` → Sync tab → revert a journal with a deliberately missing relation/unknown-kind entry; confirm the toast + `result.warnings` still surface (browser console) and server log shows the new `logging` output instead of raw stderr prints.
- `python -m kanka_wiki_updater.cli revert --journal <id>` still prints the identical human-readable output (warnings path unchanged in CLI mode).