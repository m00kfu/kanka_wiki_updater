# Fix: left sidebar scroll jumps when clicking proposals

## Context

The left-hand panel (the proposal list in `.sidebar-list`) jumps back to the top — or otherwise jumps around — whenever the user clicks on things.

**Root cause (confirmed by code reading):** `renderSidebar()` in
`kanka_wiki_updater/review/web/static/js/tree.js` rebuilds the *entire* sidebar on
every invocation, ending with `sidebar.replaceChildren(tabBar, list)`. The
`.sidebar-list` element (the actual scroll container, `overflow-y: auto; flex: 1`
per `static/css/style.css:97`) is a **brand-new element on every render**, so its
`scrollTop` is always reset to 0.

`renderSidebar()` is called on virtually every interaction:

| Trigger | Call site |
|---|---|
| Click a proposal | `selectProposal` — `static/js/actions.js:83` (also :49, :62 for sync placeholders) |
| Toggle a journal group | `toggleJournalGroup` — `static/js/tree.js:32` |
| Approve / reject / synopsis-only advance | `_advance` — `static/js/actions.js:334/341/346` |
| Save edit, add/update/delete relation, regenerate | `actions.js:377/445/471/507`, `review.js:521` |
| Keyboard `n`/`p` navigation | `main.js:314/324` |
| Tab switch, `loadProposals` refresh | `main.js:55/214` |
| **SSE `entity_progress` during a sync job** | `static/js/sync-stream.js:167` — worst case: the list yanks the user back to the top while a sync is running |

GitNexus impact on `renderSidebar`: 13 direct callers, ~27 affected execution
flows (index predates the module split, still references `app.js`). Risk label
was CRITICAL only because of caller count; the planned change is **internal to
the function** (no signature, no behavior-contract change), so real risk is LOW.

## Approach

Preserve the sidebar scroll position across re-renders, inside `renderSidebar()`
itself — one choke point that fixes every trigger table above at once.

1. **Capture before rebuild:** if a `.sidebar-list` already exists in the
   sidebar, read its `scrollTop` before `replaceChildren`.
2. **Restore after rebuild:** set the new list's `scrollTop` to the captured
   value (the browser clamps it automatically if the new content is shorter,
   e.g. after collapsing a group — that is correct behavior).
3. **Reset on tab change:** track the last-rendered tab in a module-level
   variable in `tree.js`; when `state.currentTab` differs from the last render,
   start at `scrollTop = 0` instead of restoring. Switching tabs should show a
   fresh list from the top, not carry over a stale offset.

No changes to callers, no CSS changes, no changes to the content pane
(`.content` re-render is out of scope — the complaint is the left frame).

Explicitly *not* doing (keep scope tight):
- Incremental sidebar diffing instead of full rebuild (larger refactor).
- `scrollIntoView` on keyboard `n`/`p` — with scroll preserved, adjacent
  navigation stays visible already. Can be added later if wanted.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/tree.js` — the only production
  change (~8 lines in `renderSidebar`).

## Reuse

- Existing DOM construction helpers (`makeEl`, `appendTextWithBreaks`) in
  `static/js/util.js` — untouched.
- Existing test pattern for frontend source assertions in
  `tests/test_review/test_review_web.py` (e.g. `TestSyncJavaScript`,
  `JS_MODULES` concatenation) — reuse for a regression guard.

## Steps

- [x] 1. In `tree.js` `renderSidebar()`: capture `scrollTop` of the existing
  `.sidebar-list` (if any) before `sidebar.replaceChildren(tabBar, list)`;
  restore it on the new list afterwards, unless the tab changed since the
  previous render (then `0`). Add a module-level `lastRenderedTab` variable.
- [x] 2. Add a source-assertion test in `tests/test_review/test_review_web.py`
  following the existing pattern: fetch `/static/js/tree.js` and assert the
  scroll-preservation logic is present (e.g. `scrollTop` captured before
  `replaceChildren` and restored after).
- [x] 3. Run `ruff check .`, `pytest`, `bun test`.
- [x] 4. Manual verification in the web UI (see below).

## Verification

1. `ruff check .` and `pytest tests/test_review/` pass; full `pytest` + `bun test`
   still green (frontend pure-logic tests unaffected — no DOM test harness exists).
2. Manual, `python -m kanka_wiki_updater.review.web`:
   - Scroll the proposal list partway down; click a proposal → list stays put
     (was: jumps to top).
   - Expand/collapse a journal group mid-list → position preserved (clamped
     sensibly if content shrinks).
   - Press `n`/`p` → selection moves and list stays put.
   - Approve/reject an item → list stays put.
   - Switch tabs → new tab's list starts at the top.
   - Start a sync job and scroll the list while `entity_progress` events stream
     in → no more yanking to top.
