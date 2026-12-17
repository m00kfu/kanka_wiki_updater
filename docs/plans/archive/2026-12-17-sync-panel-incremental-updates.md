# Sync-panel incremental updates + scroll preservation (audit item 13 — M18, M19)

## Context

Final polish-tier item from the UI audit fix order (`.docs/ui-audit-2026-12-17.md:573`, findings at `:330-347`). Items 1–12 already shipped (see `docs/plans/archive/2026-12-17-*.md`).

**M18 — whole sync panel rebuilt on every SSE entity event.** Every `entity_progress` frame calls `hooks.renderSyncContent()` (`sync-stream.js:131` main stream, `:381` retry stream) → `renderSyncContent()` does `content.replaceChildren(container)` (`sync.js`, two call sites). Consequences: the user's scroll in the sync dashboard jumps to top on every event; an expanded error detail re-renders collapsed mid-triage; error DOM ids are random per render (`sync.js:134` `'err-' + Math.random().toString(36).substr(2, 8)` — `substr` also deprecated). Contrast `tree.js:218-228`, which preserves sidebar scroll deliberately.

**M19 — `fadeUp` animation replays on every re-render** despite the "initial load only" comment (`style.css:819-825`). `.proposal-item` (sidebar list items, rebuilt on every selection change incl. `n`/`p` keypress — `tree.js:183`) and `.diff-container` (`review.js:281`) get fresh elements each render, so the animation re-runs and the list/diff flicker on every navigation.

**Audit-prescribed fixes:** capture/restore `scrollTop` (mirror tree.js), derive error ids deterministically from `journal_name::entity_name`, track expanded ids in state, ideally update only the changed entity card; scope `fadeUp` to first paint via an `.animate-in` class.

## Approach

### M18a — deterministic error keys + persistent expanded state

- `state.js`: add `expandedErrors: {}` to the `state` literal (map `journal::entity` → truthy when expanded). Keys reuse the existing `state.syncEntities` key format `journal_name + '::' + name` (`sync-stream.js:113`).
- `sync.js` entity-card builder: **drop the random `errId` and DOM `id` entirely.** The error indicator and close button carry `dataset.key = journalName + '::' + ent.name`; the `.error-detail` block's initial `display` comes from `state.expandedErrors[key]`. No `getElementById`, no CSS-escaping problems (entity names may contain spaces/quotes).
- `toggleErrorDetail(indicator)`: toggle `.error-detail` inside `indicator.closest('.entity-card')`; write the new state back into `state.expandedErrors[key]` (from `indicator.dataset.key`).
- `closeErrorDetail(key)`: find the card by iterating `.entity-card` elements and comparing `dataset.key` (small n, no selector escaping), hide its detail, delete `state.expandedErrors[key]`.
- `main.js` dispatcher: `close-error` case passes `ds.key` instead of `ds.err` (`main.js:281-283`).

### M18b — in-place entity-card updates

- `sync.js`: extract the per-entity card build into `buildEntityCard(ent, journalName)` (used by both the full render and the in-place patch). Journal-group elements get `dataset.journal = journalName`; cards get `dataset.key`.
- New export `updateSyncEntityCard(journalName, entityName)`:
  - Guard `state.currentTab !== 'sync'` → return (same guard as `renderSyncContent`).
  - Look up the journal group by `dataset.journal`, the card by `dataset.key`. If **either is missing** (first entity of a new journal) → fall back to full `renderSyncContent(document.getElementById('content'))` — structural change, rare.
  - Otherwise `parent.replaceChild(buildEntityCard(...), oldCard)` in place; refresh that group's `.group-progress` count text; add the `↻ Re-sync` header button when `hasError` and absent (never remove mid-triage); refresh `#syncCountSummary` via a new shared `updateCountSummary()` helper (extracted from the existing count block at the end of `renderSyncContent`).
- `sync-stream.js`: main `entity_progress` handler (`:131`) and retry `entity_progress` handler (`:381`) call `hooks.updateSyncEntityCard(data.journal_name, data.name)` instead of `hooks.renderSyncContent()`. State mutation (`state.syncEntities[key] = {...}`) stays as-is before the hook call.

### M18c — in-place phase hint

- `sync.js`: new export `updateSyncPhaseHint()` — sets `.sync-empty-hint` `textContent` to `syncPhaseText(state.syncPhase)`; no-op when the hint element is absent (entities already listed).
- `sync-stream.js` `sync_phase` handler (`:254`): call `hooks.updateSyncPhaseHint()` instead of `hooks.renderSyncContent()` (phase frames fire during long LLM waits — a full rebuild there would also lose scroll).

### M18d — scroll preservation for the remaining full rebuilds

Full renders remain for low-frequency events: status-poll fallbacks (`sync-stream.js:84,310`), `_finalizeSync` (`:330`), terminal `onerror` paths, `loadAppliedJournals`/`loadSkippedEntities`, tab switches. These must not jump either:

- `sync.js` `renderSyncContent`: add a small helper — capture `prevContainer.scrollTop` (`.sync-progress-container` is the scroller: `style.css:639` `height:100%; overflow-y:auto`) **before** `content.replaceChildren(container)`, restore on the new container **after**. Mirror the `tree.js:218-228` pattern (browser clamps when content is shorter). Apply at both `replaceChildren` call sites (idle branch + main branch) via one `replaceContent(container)` helper.

### M18 wiring

- `state.js` `hooks` (`:46-55`): add `updateSyncEntityCard: null`, `updateSyncPhaseHint: null`.
- `main.js` wiring block (`:401-405`): `hooks.updateSyncEntityCard = updateSyncEntityCard; hooks.updateSyncPhaseHint = updateSyncPhaseHint;`.

### M19 — first-paint-only animation

- `style.css:824-825`: scope the selectors — `.proposal-item.animate-in { animation: fadeUp .2s ease both; }` and `.diff-container.animate-in { animation: fadeUp .25s ease both; }`. Keep `@keyframes fadeUp` and the comment (now accurate).
- `tree.js`: module-level `var _firstSidebarPaint = false;` — the sidebar `li` builder (`tree.js:183`) appends `' animate-in'` only while the flag is false; set it true at the end of `renderSidebar`. Tab switches / selection changes no longer re-run the entrance animation.
- `review.js`: module-level `var _firstDiffPaint = false;` — `diffContainer` (`review.js:281`) gets `'animate-in'` only on its first build; set the flag there (not on empty-state/sync-tab early-return paths, which produce no diff container).

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/review/web/static/js/sync.js` | `buildEntityCard` extraction, `dataset.journal`/`dataset.key`, deterministic error keys + `expandedErrors` read, `toggleErrorDetail`/`closeErrorDetail` rewrite, new `updateSyncEntityCard`/`updateCountSummary`/`updateSyncPhaseHint`, `replaceContent` scroll preservation |
| `kanka_wiki_updater/review/web/static/js/sync-stream.js` | `entity_progress` ×2 → `hooks.updateSyncEntityCard`; `sync_phase` → `hooks.updateSyncPhaseHint` |
| `kanka_wiki_updater/review/web/static/js/state.js` | `state.expandedErrors`; two new `hooks` entries |
| `kanka_wiki_updater/review/web/static/js/main.js` | `close-error` → `ds.key`; hooks wiring |
| `kanka_wiki_updater/review/web/static/js/tree.js` | `_firstSidebarPaint` + `animate-in` class on sidebar `li` |
| `kanka_wiki_updater/review/web/static/js/review.js` | `_firstDiffPaint` + `animate-in` class on `diff-container` |
| `kanka_wiki_updater/review/web/static/css/style.css` | `.animate-in`-scoped animation selectors |
| `tests/test_review/test_review_web.py` | new/updated source-assertion tests |

## Reuse

- Scroll preservation pattern: `tree.js:218-228` (`lastRenderedTab` + `prevList.scrollTop` capture/restore).
- DOM helpers: `util.js` `makeEl` / `appendTextWithBreaks` / `syncPhaseText`.
- Hooks pattern for cross-module callbacks: `state.js:46-55`, wired in `main.js:401-405` (keeps module graph acyclic — `sync-stream.js` must not import `sync.js`).
- Entity key format `journal::name`: `sync-stream.js:113` / `state.syncEntities`.
- Test pattern: `tests/test_review/test_review_web.py` `_get_js(app, module)` + `JS_MODULES` concatenation helper; ordering assertions via `js.index(...)`.

## Impact analysis (GitNexus, run before edits)

- `renderSyncContent` — **CRITICAL** label: 1 direct caller (`_renderSyncContent`), 5 affected processes (`switchTab`, `runSync`, `loadSkippedEntities`, `loadAppliedJournals`, `regenerateSkippedEntity`). Risk contained: the refactor is internal to `sync.js` plus hook call-sites; the exported `_renderSyncContent` signature is unchanged, so all callers keep working.
- `toggleErrorDetail` / `closeErrorDetail` — LOW: dispatcher-only callers (`main.js:278-283`).
- `renderSidebar` / `renderContent` — CRITICAL labels, but M19 changes are additive class logic with no signature changes.
- **Anchor constraint:** existing tests slice source text on these anchors — keep them verbatim: `export async function runSync()` and `export async function retryJournal(journalName) {` … `// ── Sync pipeline runner` (`test_review_web.py:1310-1322`).

## Steps

- [x] 1. `state.js`: add `expandedErrors: {}` to state; add `updateSyncEntityCard` + `updateSyncPhaseHint` to `hooks`.
- [x] 2. `sync.js`: extract `buildEntityCard(ent, journalName)`; add `dataset.journal` on journal groups, `dataset.key` on cards; replace random `errId` with key-based indicator/close dataset + `state.expandedErrors` initial display.
- [x] 3. `sync.js`: rewrite `toggleErrorDetail` (closest-card toggle + state write) and `closeErrorDetail(key)` (iterate cards by `dataset.key`).
- [x] 4. `sync.js`: extract `updateCountSummary()`; add `updateSyncEntityCard()` (in-place `replaceChild` + group-count/header-button refresh + full-render fallback) and `updateSyncPhaseHint()`; export both.
- [x] 5. `sync.js`: add `replaceContent(container)` scroll-preservation helper; use at both `replaceChildren` call sites in `renderSyncContent`.
- [x] 6. `sync-stream.js`: swap `hooks.renderSyncContent()` → `hooks.updateSyncEntityCard(data.journal_name, data.name)` in both `entity_progress` handlers; `sync_phase` → `hooks.updateSyncPhaseHint()`.
- [x] 7. `main.js`: `close-error` case → `ds.key`; wire the two new hooks.
- [x] 8. M19: `style.css` `.animate-in` scoping; `tree.js` `_firstSidebarPaint`; `review.js` `_firstDiffPaint`.
- [x] 9. Tests in `tests/test_review/test_review_web.py` (see Verification); keep slice anchors intact.
- [x] 10. `ruff check .` + `ruff format .` (only the Python test file changes); `bun test` sanity.

## Verification

- `pytest tests/test_review/test_review_web.py -v` — existing sync assertions (`entity-card`/`journal-group` classes, M6/M7 slices, tree scroll tests) must still pass.
- New source-assertion tests (same style as existing ones):
  - `sync.js`: `scrollTop` capture before / restore after `replaceChildren` (ordering via `js.index`); no `Math.random()` in the error block; `dataset.key` present; `state.expandedErrors` referenced; `updateSyncEntityCard` + `updateSyncPhaseHint` exported; full-render fallback string present.
  - `sync-stream.js`: both `entity_progress` handlers contain `hooks.updateSyncEntityCard(`; `sync_phase` handler contains `hooks.updateSyncPhaseHint()`.
  - `state.js`: hooks include the two new entries; `expandedErrors` in state.
  - `main.js`: `close-error` uses `ds.key`; hooks wiring lines present.
  - `style.css` (fetch `/static/css/style.css` — no existing test does; add one): `.proposal-item.animate-in` and `.diff-container.animate-in` selectors present, bare `.proposal-item { animation` absent.
  - `tree.js` / `review.js`: `animate-in` added only behind the first-paint flags.
- `pytest` full suite + `bun test` (no frontend pure-logic changes expected).
- `ruff check .` clean.
- Manual: `python -m kanka_wiki_updater.review.web` → Sync tab, run a multi-entity sync and verify:
  1. Scroll position stays put while entity cards stream in.
  2. Expanding an error detail keeps it open across subsequent status updates for that entity (and other cards updating).
  3. A second journal starting mid-run still appears (full-render fallback) — at the preserved scroll position.
  4. `n`/`p` navigation and tab switches show no fadeUp flicker in sidebar/diff; page load still shows the entrance animation once.
  5. Applied-changes / skipped sections, revert, and journal retry still work (retry stream uses the same incremental path).