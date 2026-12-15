# Plan: Review hardening — R-N1 (stable proposal IDs) & R-N2 (XSS remnants)

## Context

Code review surfaced two defects in the review web UI:

### R-N1 — Negative-index proposal addressing → fix with stable proposal IDs

All five index-addressed routes guard only the upper bound:

| Route | Guard location (`kanka_wiki_updater/review/web/__init__.py`) |
|---|---|
| `POST /api/proposals/<int:index>/status` | `:247` |
| `POST /api/proposals/<int:index>/edit` | `:310` |
| `POST /api/proposals/<int:index>/relation` | `:330` |
| `POST /api/proposals/<int:index>/sync` | `:380` |
| `POST /api/proposals/<int:index>/regenerate` | `:534` |

Each is `if index >= len(queue): return 404`. Flask's `<int:index>` converter accepts negative integers (Werkzeug's `IntegerConverter` regex allows a leading `-`), so `POST /api/proposals/-1/status` passes the guard and `queue[-1]` silently mutates the **last** proposal.

User decision: implement **stable proposal IDs** (the "old H3" option) rather than the one-line `< 0` guard. IDs also fix a related latent bug: the sync tab injects client-only `_sync_placeholder` proposals into the `proposals` array (`app.js:2084`); acting on one via a positional index can address a *different* server proposal. With IDs, placeholders simply have no ID and cannot be actioned until resolved.

**Why not SQLite row IDs:** `_save_proposals` (`kanka_wiki_updater/core/state.py:81-88`) deletes all rows and re-inserts on every save, so row IDs are not stable. IDs must live in the proposal payload (JSON), assigned once and never changed.

### R-N2 — XSS remnants in `app.js`

Three raw interpolations remain in `kanka_wiki_updater/review/web/static/js/app.js`:

1. **`:259`** — sidebar meta row: `(p.proposal_type === 'new_entity' ? p.suggested_type : p.entity_kind || '')` interpolated raw into `<div class="meta">`.
2. **`:353`** — proposal header: `p.entity_kind` interpolated raw inside `<span>(...)</span>`.
3. **`:348` + `:354`** — `p._source_journal_url` interpolated raw into `href="..."` (new-entity and update headers).

**Nuance found while verifying:** neither existing helper is safe for the href cases:

- `escapeHtml` (`app.js:944-948`) serializes via DOM textNode → escapes `& < >` but **not quotes**.
- `escapeJsHtml` (`app.js:950-954`) adds `'`-escaping and newline→`<br>` but **also does not escape `"`**.

A value containing `"` breaks out of the double-quoted attribute even after either helper, and escaping alone would not stop a `javascript:` scheme URL. So the href fix needs quote-aware escaping **plus** a scheme whitelist.

Mitigating context: `_source_journal_url` is only ever built server-side by `_build_journal_url` (`kanka_wiki_updater/sync/synopsis_generator.py:79-81`) as `https://app.kanka.io/campaigns/{KANKA_CAMPAIGN_ID}/journal/{journal_id}` — exploitability is low, but the fix is cheap.

## Approach

### R-N1 — Stable proposal IDs

**ID format & assignment.** Each proposal payload gains a `proposal_id`: `uuid.uuid4().hex` (32-char lowercase hex — URL-safe, no escaping needed). Assigned in **one place**: `state.load_queue()` backfills any proposal missing `proposal_id` and persists immediately when it added any (migrate-on-first-read). This covers:

- legacy DB rows (one extra write after upgrade, then never again),
- proposals appended during sync (`append_to_queue` / `update_queue` — they carry no IDs until the next load, which is before any consumer can reference them: the frontend only ever sees proposals through `GET /api/proposals` → `queue_manager.load_queue()` → `state.load_queue()`).

No schema change (payloads are JSON blobs); `tree_state`, `applied_batches`, and the CLI revert tooling are untouched (revert reads applied-batch payloads; an extra key is harmless).

Explicit non-goal: assigning IDs at creation sites (`ingest_journal.py:166/:291`, `synopsis_generator.py:775`) would be redundant given load-time backfill — keeps the change to a single code path.

**Routes** (`review/web/__init__.py`). Change all five routes from `<int:index>` to `<proposal_id>` (Flask string converter). Add a lookup helper in `queue_manager`:

```python
def find_proposal(queue, proposal_id):
    """Return the proposal dict with this ID, or None."""
    for p in queue:
        if p.get('proposal_id') == proposal_id:
            return p
    return None
```

Each route: load queue → `find_proposal` → 404 if `None` → proceed with the proposal **dict** (no positional indexing anywhere). Garbage/negative/"-1" IDs simply don't match → 404; the negative-index bug class disappears entirely. In `update_status`, the post-apply reload + mutation-carryover loop (`:277-290`) re-looks-up by ID instead of `queue[index]`.

**queue_manager helpers → dict-based.** The five mutation helpers currently take `(queue, index, ...)`; their only callers are the web routes (verified by grep — no direct test callers). Switch them to operate on the proposal dict directly:

- `edit_proposal_text(proposal, text)` — reads `proposal['proposal_type']` itself (route no longer passes it).
- `update_status(proposal, status_value)`
- `add_relation_change(proposal, action, target_name, relation='', attitude='', reason='', owner_name='')`
- `delete_relation_change(proposal, target_name)`
- `update_relation_change(proposal, target_name, **fields)`

Update the module docstring (currently says helpers operate on "a queue list"). This removes index addressing from the entire mutation path, not just the HTTP boundary.

**Frontend** (`app.js`). Nine API call sites currently build URLs from `selectedIndex` / a re-resolved `idx`: `:1150`, `:1265`, `:1304`, `:1340`, `:1402`, `:1463`, `:1516`, `:1537`, `:1561`. Changes:

- Add a helper: `function currentProposalId() { var p = selectedIndex !== null ? proposals[selectedIndex] : null; return p ? p.proposal_id : null; }` — all call sites use it; if `null` (placeholder or nothing selected), show a toast ("wait for sync to complete" / no-op) instead of firing a request.
- The batch-approve loop (`:1240-1275`) currently re-resolves the queue and scans for `idx` each iteration ("queue reloads between applies can shift indices"); with IDs it matches by name+journal and uses `qp.proposal_id` directly in the URL — the re-resolution dance simplifies.
- Sidebar rendering (`selectProposal(cIdx)`, `childIndices`, `visibleIndices`) stays index-based internally — indices are a render-time construct, never sent to the server.

**tree_state `selected_id`: no change.** It already uses a stable composite (`jName + '::' + entity_name`, `app.js:930`) with a placeholder-resolution fallback (`:2343-2370`). Switching it to `proposal_id` would break placeholder matching (resolved proposals get different IDs) for no robustness gain at the API layer. Documented as considered-and-rejected.

### R-N2 — Escape fixes

- **Text contexts (`:259`, `:353`):** wrap with `escapeJsHtml(...)` — consistent with the escaped neighbors (`:258`, `:347`, `:350`, `:356`). For `:259` wrap the whole ternary: `escapeJsHtml(p.proposal_type === 'new_entity' ? p.suggested_type : p.entity_kind || '')`.
- **href contexts (`:348`, `:354`):** two-layer fix:
  1. Scheme whitelist — only render the link when the URL starts with `https://` (all real URLs are `https://app.kanka.io/...`; this also kills `javascript:` injection).
  2. Quote-aware attribute escape — add a tiny helper next to `escapeHtml`:
     ```js
     function escapeAttr(str) {
       return escapeHtml(str || '').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
     }
     ```
     and use `escapeAttr(p._source_journal_url)` inside `href`.

## Files to modify

- `kanka_wiki_updater/core/state.py` — `load_queue()` backfills `proposal_id` (+ persist when added); `import uuid`.
- `kanka_wiki_updater/review/queue_manager.py` — new `find_proposal()`; five mutation helpers switched from `(queue, index, ...)` to `(proposal, ...)`; docstrings.
- `kanka_wiki_updater/review/web/__init__.py` — five routes `<int:index>` → `<proposal_id>` + dict-based lookup; `update_status` carryover re-lookup by ID.
- `kanka_wiki_updater/review/web/static/js/app.js` — `currentProposalId()` helper; nine API call sites; batch-approve loop simplification; `escapeAttr` helper; R-N2 escapes at `:259`, `:348`, `:353`, `:354`.
- `tests/conftest.py` — `mock_queue` fixture assigns explicit `proposal_id`s (e.g. `'pid-0'`, `'pid-1'`).
- `tests/test_review/test_review_web.py` — ~63 index URLs → ID URLs; new tests (below).
- `tests/test_review/test_synopsis_only_apply.py` — 2 index URLs → ID URLs.
- `tests/test_review/test_entity_index_cache.py` — 2 index URLs → ID URLs.

## Reuse

- `escapeJsHtml` (`app.js:950`) / `escapeHtml` (`app.js:944`) — existing helpers used by neighboring lines.
- `app_with_queue` + `mock_queue` fixtures (`tests/conftest.py:60`, `:97`) — extend with IDs rather than replace.
- Existing invalid-index test pattern (`tests/test_review/test_review_web.py:111` `test_update_status_invalid_index`) — extend for unknown-ID cases.
- `_build_journal_url` (`kanka_wiki_updater/sync/synopsis_generator.py:79`) — confirms href URLs are always `https://` server-side.
- GitNexus: run `impact()` upstream on `update_status`, `edit_proposal`, `update_relation`, `sync_proposal`, `regenerate_proposal_route`, the five `queue_manager` helpers, and `state.load_queue` before editing (AGENTS.md requirement); `detect_changes()` before commit.

## Steps

- [x] 1. GitNexus `impact()` on all symbols touched below; note blast radius (expected: web routes + queue_manager helpers + tests only).
- [x] 2. `core/state.py`: in `load_queue()`, backfill `proposal_id = uuid.uuid4().hex` for proposals missing it; persist via existing save path only when at least one ID was added.
- [x] 3. `review/queue_manager.py`: add `find_proposal(queue, proposal_id)`; convert the five mutation helpers to proposal-dict signatures; update module/function docstrings.
- [x] 4. `review/web/__init__.py`: switch the five routes to `<proposal_id>` + `find_proposal` lookup (404 on miss); replace `queue[index]` usage with the proposal dict; `update_status` post-apply carryover re-looks-up by ID.
- [x] 5. `tests/conftest.py`: `mock_queue` fixture assigns explicit `proposal_id`s.
- [x] 6. Update all existing route tests to ID URLs (`test_review_web.py`, `test_synopsis_only_apply.py`, `test_entity_index_cache.py`).
- [x] 7. New tests: unknown ID → 404 on each of the five routes; legacy proposal (seeded without ID) gets a generated `proposal_id` via `GET /api/proposals`, the ID persists across reloads, and the proposal is actionable by that ID; rejecting one proposal leaves other IDs unchanged; dict-based `queue_manager` helper unit tests.
- [x] 8. `app.js`: add `currentProposalId()` + `escapeAttr` helpers; update the nine API call sites to use proposal IDs (null → toast/no-op); simplify the batch-approve loop to use `qp.proposal_id`.
- [x] 9. `app.js`: R-N2 escapes — `escapeJsHtml` at `:259` and `:353`; `https://` check + `escapeAttr` on `_source_journal_url` href at `:348` and `:354`.
- [x] 10. `ruff check . --fix` + `ruff format .`; full `pytest`; GitNexus `detect_changes()` to confirm scope.
- [x] 11. Manual check: start the web UI; select a proposal, approve/reject/edit/regenerate (verify ID-based calls in devtools); confirm legacy DB proposals work; verify sidebar meta + headers render and the source-journal link opens Kanka.

## Verification

- `pytest` full suite — existing tests pass with ID URLs; new regression tests pass.
- `ruff check .` clean; `ruff format .` applied.
- Manual negative-addressing check: `curl -X POST http://127.0.0.1:5555/api/proposals/-1/status -H 'Content-Type: application/json' -d '{"status":"rejected"}'` → 404 (route no longer parses integers), and `GET /api/proposals` shows the last proposal unchanged. Same for a garbage ID like `/api/proposals/nope/status`.
- Legacy migration check: seed a queue without `proposal_id`s, `GET /api/proposals` → IDs present and stable across repeated GETs.
- Manual UI: proposal headers show entity kind / suggested type; "← source journal" link works (https, quote-escaped); sync-tab batch approve still works end-to-end.
- GitNexus `detect_changes()` before commit shows only the expected symbols/flows.
