# Plan: Batch-approve all proposals for a journal entry

> **Date:** 2026-12-12
> **Status:** ✅ Implemented — ruff clean, 594 tests pass, JS syntax + IDE diagnostics clean

## Context

The New tab groups pending proposals by journal entry (sidebar tree), but approval is strictly
per-proposal (`approveAll()` / keyboard `a`). Reviewing a journal with many entities means N
separate clicks. Goal: one "Approve all" button on each journal group header that applies every
pending proposal of that journal to Kanka, with live progress and a clear outcome summary.

Verified code facts:

- Approval is **immediate apply**: `POST /api/proposals/<int:index>/status`
  (`kanka_wiki_updater/review/web/__init__.py:245`), valid statuses
  `('approved_all', 'approved_synopsis_only', 'rejected')`, applies under `_sync_lock`
  (`__init__.py:260`), returns the updated proposal + `sync` result `{ok, message, warnings}`.
- **Ordering matters:** `new_entity` proposals must apply before `update` proposals referencing
  them as relation targets (AGENTS.md gotcha).
- Journal group header: `tree-journal-header` div (`static/js/app.js:225-230`) with
  `onclick="toggleJournalGroup(...)"` — an embedded button must `event.stopPropagation()`.
- `_sync_placeholder` entries (`app.js:1858`) are client-side-only live inserts during a running
  sync — never batch-approve them; guard while a sync job is active.
- `apiCall()` (`app.js:1091`) returns `null` on non-2xx **and shows its own error toast** — the
  batch loop should use raw `fetch` instead so one summary toast is the single failure report.
- Post-mutation refresh helper: `loadProposals()` (`app.js:1960`) — refetches queue + tree-state,
  restores selection, re-renders sidebar/content.
- Pre-action confirm pattern: `confirm(msg)` (`app.js:817`, revertJournal). Loading overlay:
  `showLoading(message, detail)` / `hideLoading()` (`app.js:1439/1469`) with live-updatable
  `loadingText`/`loadingDetail` elements.
- Local `proposals` array indices can drift from server indices (placeholders appended), so batch
  targets resolve by `(entity_name, source_journal)` against a fresh server list, never local index.

## Approach

**Client-side sequential loop reusing the existing endpoint — no backend changes.**

1. "Approve all" button on each journal group header in the **New tab only** (`currentTab === 'new'`),
   rendered when the journal has ≥1 still-pending child (status not applied/rejected). Inline
   `onclick` with `event.stopPropagation()`.
2. `confirm("Apply all N proposals for '<journal>' to Kanka?")` before starting.
3. Build target list from the fresh server queue (`GET /api/proposals`): entries with
   `source_journal === journal` and pending status, **sorted `new_entity` first** (stable within
   class). Skip `_sync_placeholder` entries.
4. Loop per target: re-fetch `GET /api/proposals` → find first pending entry matching
   `(entity_name, source_journal)` → `fetch` POST `{"status": "approved_all"}`. Fresh resolution
   each iteration is immune to index drift; re-running after a partial failure retries only what's
   still pending. Raw fetch (not `apiCall`) so per-item error toasts don't spam — failures collected.
5. **Progress:** overlay updated live each iteration: `Approving k/N — <entity name>` via
   `loadingText`/`loadingDetail`.
6. **Failures:** continue through the batch; final toast — success: `Approved X/Y for '<journal>'`;
   partial: warning `Approved X/Y — failed: <names>`; all-failed: error toast. Failed items stay
   pending and are re-attemptable by clicking the button again.
7. **Guards:** module-level `_batchApproving` flag (button disabled + early return while set);
   refuse while a sync job is running (placeholder entries present / sync active state).
8. On completion: `hideLoading()`, `await loadProposals()` (refresh + re-render), summary toast.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/app.js` — header button in `renderSidebar()` (~line 225),
  new `batchApproveJournal(journalName)` async function + `_batchApproving` guard flag.
- `kanka_wiki_updater/review/web/static/css/style.css` — `.btn-batch-approve` small ghost button
  inside `.tree-journal-header` (style.css:841), styled after `.btn-retry-journal` (style.css:751);
  ensure no layout shift when collapsed/expanded.

Backend (`review/web/__init__.py`) untouched.

## Reuse

- `POST /api/proposals/<int:index>/status` (`review/web/__init__.py:245`) — apply + revert logging
- `getJournalGroups()` (`app.js:151`), `renderSidebar()` (`app.js:187`) — tree rendering
- `loadProposals()` (`app.js:1960`) — post-batch refresh/re-render
- `showLoading`/`hideLoading` (`app.js:1439/1469`), `showToast` (`app.js:1428`),
  `confirm()` pattern (`app.js:817`), `escapeJs`/`escapeJsHtml` (`app.js:926/936`)
- Button-in-header precedent: Re-sync button (`app.js:594`, `.btn-retry-journal`)

## Steps

- [x] 1. `renderSidebar()`: add "Approve all" button to `tree-journal-header` when `currentTab === 'new'` and the group has pending children; `onclick="event.stopPropagation(); batchApproveJournal('...')"` with `escapeJs(jName)`.
- [x] 2. Implement `batchApproveJournal(journalName)`: guard (`_batchApproving`, sync-active) → confirm → fresh-fetch target list, `new_entity` first → sequential POST loop with live overlay progress → collect failures.
- [x] 3. Post-batch: `hideLoading()`, `await loadProposals()`, summary toast (success/warning/error per outcome).
- [x] 4. CSS: `.btn-batch-approve` ghost style in tree header; verify expanded/collapsed rows don't shift.
- [x] 5. `ruff check .` + `pytest tests/ -q` (backend untouched; regression only).

## Verification

- Manual: journal with several pending proposals (incl. ≥1 new-entity) → one click applies all to
  Kanka, new entities first; live progress visible; summary toast; forced failure on one item
  leaves it pending, warning toast lists it, re-clicking retries only it.
- Button absent for journals with no pending proposals; no-op while sync is running or another
  batch is in progress; button doesn't toggle group expansion.
- `pytest tests/ -q` green; `ruff check .` clean.