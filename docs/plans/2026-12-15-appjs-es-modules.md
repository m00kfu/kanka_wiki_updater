# Plan: app.js structural fix — ES modules + DOM-API rendering + bun tests (audit item 17)

## Context

`.docs/maintainability-audit-2026-12-15.md` item 17 (P2 — frontend):
`kanka_wiki_updater/review/web/static/js/app.js` is **2460 LOC**, a single classic
script with **22 inline `onclick=` handlers** (plus **7 more in
`templates/index.html`**) and ~24 top-level mutable globals. The handlers build
JS strings inside HTML attributes via 8 `escapeJs()` call sites — the highest-risk
escaping context. The audit's structural fix: ES modules + `addEventListener`/
`dataset`, dropping the string-injection surface.

User decisions (2026-12-15): **split into domain modules**, **DOM-API rendering**
(createElement/textContent instead of innerHTML templates), and **add a bun test
harness** for extracted pure logic.

Evidence gathered:

- Loaded at `templates/index.html:72`; inline script `index.html:68-71` injects
  `const proposals = {{ PROPOSALS | tojson }}` (read by app.js as a global) and
  `const campaignId` — **`campaignId` is dead** (zero uses in the repo; only
  `routes_review.py:32` passes it to the template). Flask serves `static/` via
  its default static folder — no routing changes needed for new JS files;
  `.js` gets `text/javascript`, fine for `type="module"`.
- 22 `onclick=` sites in app.js → 15 distinct actions; string args are journal
  names, entity names, error IDs, and proposal/relation indices
  (`selectProposal(cIdx)`, `deleteRelation(rcIdx)`, `saveRelationEdit(idx)`).
  Backend routes are already stable-ID based (audit H3/R-N1); index→id mapping
  stays internal (`currentProposalId`, `app.js:1159`). **Non-goal:** changing
  frontend addressing.
- `index.html` static handlers: `saveEdit`, `cancelEdit`, `approveAll`,
  `approveSynopsisBtn`, `regenerateProposal`, `rejectCurrent`,
  `toggleShortcuts` (lines 17-18, 31-34, 43) — only `saveEdit`/`cancelEdit` lack
  ids.
- Escape helpers (`app.js:944-974`): `escapeJs` (8 uses, all onclick contexts —
  dies with delegation), `escapeJsHtml` (27 uses, template text), `escapeHtml`
  (4), `escapeAttr` (4), `stripHtml` (3: textarea value at `:415`,
  `normalizeDiffLines` at `:991`). With DOM-API rendering the four HTML-escape
  helpers disappear; `stripHtml` survives (diff normalization parses
  server-provided HTML).
- 14 `innerHTML` sites; real render targets: sidebar (`:272`), content panel
  (`:296,499,573,662`), completion summary (`:1753`), status badges
  (`:1877,1887,2188` — inject `data.status.toUpperCase()`), datalist clears
  (`:48,78`), spinner (`:794`, static), plus the two escape/strip implementations.
- `setInterval(updateStats, 5000)` and `initApp()` self-run at file end
  (`app.js:2428-2440`); document-level keydown/click listeners at `:1667,1713,1723`.
- **Python tests coupled to JS content** (`tests/test_review/test_review_web.py`):
  - `TestNewlineEscaping` (`:737`, ACTIVE) asserts `function escapeJs`,
    `escapeJsHtml` `<br>`/backslash behaviour, no raw newlines in its body, and
    `test_proposal_with_newlines_does_not_break_html` fetches `/static/js/app.js`
    for `function escapeJsHtml` + `<br>`. These break when the helpers go.
  - `test_sse_handler_uses_typed_events` (`:838`) fetches app.js for
    `entity_progress`/`proposal_pushed` strings — moves to the sync module.
  - `TestSyncTabHtml`/`TestSyncJavaScript`/`TestSwitchTabCancelEdit`
    (`:670,695,719`) are skipped with stale reason "Frontend HTML/JS removed
    during refactor" (the JS exists) — re-point or re-enable.
  - `TestIndexPage` (`:405`) only checks status/content-type — safe.
- No JS test harness; `package.json` currently only declares `bun ^1.3.14`
  (bun 1.3.14 installed). Python suite (877 passed) doesn't cover JS behavior.

## Approach

Four shippable commits, each leaving `ruff check` + `pytest` green and the UI
manually verifiable:

**C1 — Kill the `onclick` surface (delegation, still one classic script).**
Replace all 22 app.js handlers + 7 template handlers with
`data-action="…" data-*="…"` attributes; one document-level delegated click
listener dispatches via `e.target.closest('[data-action]')` (closest() picks the
innermost element, so the journal-header/batch-approve `stopPropagation` pair
needs no special handling). Static template buttons get wired directly with
`addEventListener` (add ids to Save/Cancel). Delete `escapeJs` (5 helpers → 4).
**Same commit:** rewrite `TestNewlineEscaping` (see Files).

**C2 — ES module split (behavior-preserving move).**
`<script type="module" src="…/js/main.js">`; server data via explicit
`window.APP_DATA = { proposals: {{ PROPOSALS | tojson }} }` (Flask `tojson`
already `\u003c`-escapes — the real XSS guard for the bootstrap). Drop dead
`campaignId` (template + `routes_review.py:32` kwarg; no test asserts it).
Move code into domain modules with the acyclic dependency graph below. Add the
bun harness + tests for the extracted pure helpers.

**C3 — DOM-API rendering.**
Convert the render targets (sidebar, content panel ×4, completion summary,
badges, spinner) to `createElement`/`textContent`/`replaceChildren`; wiki-link
and journal-link display become text nodes / anchor elements; the https-only
journal-URL check becomes a pure `isSafeJournalUrl(url)`. Delete `escapeHtml`,
`escapeJsHtml`, `escapeAttr`; keep `stripHtml`. Re-point the stale skipped test
classes.

**C4 — Docs.** AGENTS.md package-layout note for the new `static/js/` modules.

### Module layout (`kanka_wiki_updater/review/web/static/js/`)

```
main.js        entry: initApp, switchTab, delegation dispatcher, keyboard,
               setInterval(updateStats), loadProposals refresh orchestration
state.js       all mutable state (ex-state globals) + APP_DATA bootstrap +
               pure selectors made pure: getPending(proposals),
               getVisibleIndices(proposals, treeState), getJournalGroups(...)
api.js         apiCall
util.js        stripHtml (DOM-based, kept), isSafeJournalUrl
diff.js        normalizeDiffLines, computeDiff, renderUnifiedDiff,
               renderSideBySideDiff (DOM builders in C3)
ui.js          showToast, showLoading/hideLoading, shortcuts overlay,
               showCompletionSummary, updateSyncIndicator
datalists.js   type/entity datalists, loadKnownTypes, loadEntities
tree.js        renderSidebar, updateStats, tree expand/selection state fns
review.js      renderContent (detail pane), relation-editor UI, edit mode UI
actions.js     approveAll, batchApproveJournal, approveSynopsisOnly,
               rejectCurrent, _advance, startEdit/saveEdit/cancelEdit,
               saveRelationEdit, addRelation, deleteRelation,
               regenerateProposal, reviewNewProposals
sync.js        sync panel, applied-changes/revert, skipped entities,
               runSync, retryJournal, timers
sync-stream.js SSE lifecycle (connectSyncStream/connectRetryStream,
               typed event dispatch, reconnect/poll fallback) — split out
               because sync.js hit ~980 LOC after the C2 move; callbacks
               injected via state.js hooks to keep the pair acyclic
```

Dependency edges (acyclic): `state ← {api, util, diff, ui}`;
`{api, state} ← {datalists, refresh-in-main}`; `{state, api, diff, ui, util} ← review`;
`{state, api, tree, review, ui, refresh} ← actions`; `{state, api, ui, tree, refresh} ← sync`;
`main` imports everything and owns cross-cutting wiring (switchTab calls
cancelEdit → lives in main to keep tree/actions acyclic). If `sync.js` exceeds
~900 LOC after the move, split `sync-stream.js` out — **done**: sync.js reached
~980 LOC, so the split shipped with C3.

### data-action inventory (C1)

| Current | New |
|---|---|
| `switchTab('new'\|'reviewed'\|'sync')` ×3 | `data-action="switch-tab"` (+ existing `data-tab`) |
| `toggleJournalGroup(name)` | `data-action="toggle-journal" data-journal` |
| `stopPropagation(); batchApproveJournal(name)` | `data-action="batch-approve" data-journal` |
| `selectProposal(cIdx)` | `data-action="select-proposal" data-index` |
| `regenerateProposal()` ×4 | `data-action="regenerate"` |
| `toggleDiffView()` | `data-action="toggle-diff"` |
| `startEdit('synopsis')` | `data-action="edit" data-field="synopsis"` |
| `deleteRelation(rcIdx)` | `data-action="delete-relation" data-index` |
| `addRelation()` | `data-action="add-relation"` |
| `runSync()` | `data-action="run-sync"` |
| `retryJournal(name)` ×2 | `data-action="retry-journal" data-journal` |
| `toggleErrorDetail(event)` | `data-action="toggle-error" data-err` |
| `closeErrorDetail(errId)` | `data-action="close-error" data-err` |
| `revertJournal(key)` | `data-action="revert-journal" data-key` |
| `regenerateSkippedEntity(j, e, btn)` | `data-action="regen-skipped" data-journal data-entity` (use `e.currentTarget`) |
| `reviewNewProposals()` | `data-action="review-new"` |
| template: save/cancel/approve/synopsis-only/regenerate/reject/shortcuts | direct `addEventListener` in main.js (add ids to Save/Cancel) |

## Files to modify

- `kanka_wiki_updater/review/web/static/js/app.js` → split into the 11 modules above (C1 edits it in place; C2 replaces it)
- `kanka_wiki_updater/review/web/templates/index.html` — script tags, `window.APP_DATA`, drop `campaignId`, ids for Save/Cancel, remove 7 static `onclick=`
- `kanka_wiki_updater/review/web/routes_review.py:32` — drop `KANKA_CAMPAIGN_ID` kwarg
- `tests/test_review/test_review_web.py` — C1: rewrite `TestNewlineEscaping` (keep the newline-proposal render test; replace escapeJs/escapeJsHtml string assertions with: template serves the module entry, served JS contains no `onclick=`, `window.APP_DATA` present; newline-safety of diff logic covered by bun tests). C2: `_get_js` helper → fetch module files; re-point `test_sse_handler_uses_typed_events` at `sync.js`. C3: re-enable/re-point `TestSyncTabHtml`, `TestSyncJavaScript`, `TestSwitchTabCancelEdit` (stale skip reasons) or delete with justification.
- `tests/js/*.test.js` + `package.json` `"scripts": {"test": "bun test"}` (C2)
- `AGENTS.md` — js module layout note (C4)

## Reuse

- `computeDiff` LCS engine (`app.js:995-1032`), `normalizeDiffLines` (`:988`),
  `stripHtml` (`:969`) — move as-is into `diff.js`/`util.js`; first bun-test targets.
- `apiCall` (`app.js:1126`) — `api.js` export.
- `sourceJournalLink`'s https-prefix check (`app.js:981-984`) — extracted as pure
  `isSafeJournalUrl` in `util.js`, bun-tested; anchor built via DOM in C3.
- Tree selectors (`getVisibleIndices`, `getJournalGroups`, `getCurrentExpanded`,
  `app.js:103-166`) — refactored to pure functions over `(proposals, treeState)`
  in `state.js`; bun-tested.
- Existing `addEventListener` patterns at `app.js:525-530` (inline editor) and
  the SSE listeners (`:1843+`) — style precedent for the conversion.
- `data-tab` attributes already on tab buttons (`app.js:193-195`).

## Steps

- [x] **C1**: add delegated dispatcher + convert all 22 app.js `onclick=` sites per inventory table; wire 7 template handlers; delete `escapeJs`; rewrite `TestNewlineEscaping`; `grep` gate: no `onclick=` anywhere
- [x] **C2**: create module files (mechanical move); `type="module"` + `window.APP_DATA`; drop `campaignId` (template + route kwarg); add `bun test` script + `tests/js/` (computeDiff, tree selectors, isSafeJournalUrl, stripHtml-adjacent pure logic); pytest green
- [x] **C3**: convert render targets to DOM API; delete `escapeHtml`/`escapeJsHtml`/`escapeAttr`; badges via `textContent`; re-point stale skipped test classes; manual full-UI pass
- [ ] **C4**: AGENTS.md layout note; final `ruff check` + `pytest` + `bun test`

## Verification

- Gates per commit: `ruff check .`, `pytest` (all 877+), `bun test` (from C2),
  `grep -rn "onclick=" kanka_wiki_updater/review/web/` → empty,
  `grep -n "escapeJs" ` → empty.
- Manual (`python -m kanka_wiki_updater.review.web` at :5555), covering every
  converted action: tab switching (incl. edit-cancel on switch), journal
  group expand/collapse, batch-approve journal, proposal select, approve all /
  synopsis-only / reject, inline synopsis + name edit (save/cancel/Escape),
  relation add/edit/delete, regenerate (incl. error-stub retry + higher-max_tokens
  variant), diff view toggle (unified/side-by-side), sync run + SSE progress +
  entity cards, retry-journal stream, applied-changes revert + conflict warnings,
  skipped-entity regen, error-detail toggles, keyboard shortcuts overlay,
  toasts/loading overlay, sync header indicator, 5s stats refresh.
- Check browser console for module-loading errors (404/MIME) and that
  `window.APP_DATA.proposals` matches the seeded queue.
