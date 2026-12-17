# Revert overlay: show only the current entry

Date: 2026-12-16 · Status: SHIPPED (commit cb23f3d)

## Context

After the revert-progress-stream feature shipped (`docs/plans/archive/2026-12-16-revert-progress-stream.md`),
the journal-revert loading overlay renders a growing per-entry list (one `✓`/`…`/`✗` row per
change, appended under the detail line). User feedback: that list is too noisy — "Just showing
the current entry being reverted is fine."

The overlay already has the right mechanism: each `revert_progress` frame calls
`updateLoading(undefined, 'Reverting i/N: <entity>…')` / `'Reverted i/N — <entity> ✓/✗'`,
which is exactly a single rotating current-entry line. The change is to **remove the list**
and keep that detail line.

Side note: the user also reported a sync appearing to hang at "Processing journal 1/1" —
diagnosed as the per-journal new-entity-scan LLM call (up to `LLM_TIMEOUT_SECONDS` = 600 s,
default, core/config.py:231) which runs before the first entity card appears; job-thread
exceptions are caught and surfaced as `failed` (sync_orchestrator.py:273). User confirmed
(m00524): "The hanging is not a problem" — **out of scope**, no changes there.

## Approach

Remove the per-entry list rendering from the revert overlay; keep the dynamic detail line
(`updateLoading`) as the sole progress display. Backend frames (`revert_progress`,
`revert_result`) are untouched — this is frontend-only.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/sync-stream.js`
  - Delete `_revertRows`, `_revertTotal` module state (list-only; `data.total` is already used
    directly in the detail-line strings), `_revertProgressList()`, `_renderRevertProgress()`.
  - In the `revert_progress` handler: drop the `_revertRows[idx]` writes, the gap-guard
    `while` loop, and the trailing `_renderRevertProgress()` call; keep both `updateLoading`
    calls and the `_revertTotal = data.total` removal (no longer read anywhere).
  - `resetRevertUi()`: drop `_revertRows = []`, `_revertTotal = 0`, and the
    `loadingProgressList` removal; keep stream close + flag resets.
  - `_finalizeRevert()`: drop the `loadingProgressList` removal line.
  - Update the module header comment ("Progress renders inside the loading overlay" →
    detail line shows the current entry only).
- `kanka_wiki_updater/review/web/static/css/style.css:620-639` — delete the
  `.loading-progress-list`, `.loading-progress-item`, and
  `.loading-progress-{running,done,failed}` rules (sync-stream.js is their only consumer).

No changes to: backend routes/orchestrator (frames unchanged), `sync.js`
(`resetRevertUi` call site stays), `ui.js` (`updateLoading`/`showLoading` unchanged),
`util.js`, or the sync overlay paths (sync-stream.js:367/445 keep using `updateLoading`).

## Reuse

- `updateLoading(message, detail)` — ui.js:74; already drives the per-entry detail line.
- Existing reconnect/poll fallback (`_pollRevertStatusUntilDone`, `onerror` status poll) and
  finalize logic (`_revertResult`/`_revertLastError`) are untouched.

## Steps

- [x] 1. sync-stream.js: remove list state + rendering as itemized above; keep detail-line
  `updateLoading` calls; update header comment.
- [x] 2. style.css: delete `.loading-progress-*` rules (~lines 620-639).
- [x] 3. `ruff check . && ruff format . && pytest && bun test` (frontend-only change; expect
  no test edits — no JS test asserts the list, and the Python revert tests assert backend
  SSE frames, which are unchanged).
- [x] 4. Manual check: revert a multi-change journal → overlay shows only the rotating
  "Reverting i/N: …" / "Reverted i/N — … ✓" line, no list; summary toast + Applied-panel
  refresh still work.

## Verification

- `bun test` — util/stream pure-logic tests stay green (none reference the list).
- `pytest tests/test_review/test_review_web.py -k revert` — backend frame contract unchanged.
- Full suite + ruff per project convention.
- Browser: revert overlay UX check (current-entry line only), plus a quick sync-run check that
  the sync overlay is unaffected.