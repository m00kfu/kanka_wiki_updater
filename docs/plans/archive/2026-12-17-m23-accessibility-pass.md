# M23 Full Accessibility Pass — 2026-12-17

UI audit item 14 ("Accessibility pass beyond the toast", M23 full). The toast
partial (`role="status" aria-live="polite"` on `#toast`) already shipped in
`docs/plans/archive/2026-12-17-ui-audit-quick-wins.md`. This plan covers the
remainder of the consolidated M23 finding from `.docs/ui-audit-2026-12-17.md`.

## Context

The review web UI is largely mouse-only: the sidebar tree (journal group
headers, proposal items) has no keyboard path at all, clickable non-button
elements (draft-edit div, error indicator/close spans) have none either, the
shortcuts toggle and loading overlay lack ARIA state, relation inputs rely on
placeholder text, and `.btn` has no focus/disabled styling. For a
keyboard-shortcut-driven tool this is a gap (audit root-cause note #4).

All audit line refs were re-verified against current source (post ES-module
split, post quick-wins pass) — findings below reflect today's code.

### User decisions (2026-12-17)

1. **Tree keyboard pattern:** Tab stops + Enter/Space (not full ARIA tree /
   roving tabindex / arrow keys in the list).
2. **Clickable non-buttons:** convert to native `<button>` elements.
3. **Sync-tab announcements:** coarse only — phase hint + completion banner;
   no per-entity-card announcements.

## Findings (verified against current source)

1. **Sidebar tree is mouse-only** (`static/js/tree.js::renderSidebar`):
   - Journal group headers: plain `div.tree-journal-header` with
     `data-action="toggle-journal"` — no `tabindex`/`role`/`aria-expanded`/keydown.
     The header contains a nested `<button>` (batch-approve, New tab) — a
     nested button makes `role="button"` on the header invalid, and a div
     header can't legally contain one either if the header itself becomes the
     toggle target.
   - Proposal items: `<li class="proposal-item">` with
     `data-action="select-proposal"` — no `tabindex`/keydown.
   - Tab buttons: real `<button>`s (already keyboard-operable) but lack
     `role="tab"`/`aria-selected`; no `role="tablist"`; `#content` has no
     `role="tabpanel"`.
2. **Clickable non-buttons without keyboard path:**
   - New-entity draft line (`review.js` ~316): `div.diff-line` with
     `data-action="edit"` + a "Click to edit" hint div.
   - Error indicator `⚠` span + error close `✗` span (`sync.js::buildEntityCard`
     ~33-45): `data-action="toggle-error"` / `close-error`, no role/label.
3. **Shortcuts toggle** (`index.html` `#shortcutToggle`): no
   `aria-haspopup`/`aria-expanded`/`aria-controls`; open/close state
   (`ui.js::toggleShortcuts`/`hideShortcuts`) not reflected to AT. Escape
   already closes the dropdown (main.js); the dropdown has no focusable
   content, so keeping focus on the toggle + `aria-expanded` is sufficient
   (no focus trap needed).
4. **Loading overlay** (`index.html` `#loadingOverlay`): `display:none` when
   hidden (style.css:581-592) — a `role="status"` region announces only while
   visible. No interactive content inside → no focus trap needed.
5. **Relation inputs** (`review.js` ~354-423): `rel-type-input`,
   `rel-target-input`, `#newRelTarget`, `#newRelAction`, `#newRelRelation`,
   `#newRelAttitude`, and the `#synopsisEditor` textarea — placeholder-only,
   no `<label>`/`aria-label`.
6. **No focus/disabled styles** (`style.css`): `.btn` has `:hover` only
   (429-441); `.btn:disabled` is reachable (approve disabled on LLM error
   stubs, review.js ~445; `.btn-regen-entity:disabled` exists at :939). No
   `:focus-visible` rules anywhere.

## Approach

### 1. Sidebar tree (`tree.js::renderSidebar`)

- **Journal header → native `<button>`** inside a new `.tree-journal-row`
  flex wrapper: `button.tree-journal-header` (`type="button"`, keeps
  `data-action="toggle-journal"` + `data-journal`, gains `aria-expanded`),
  followed by the batch-approve `<button>` as a **sibling** (nested buttons
  are invalid HTML/ARIA). Visual delta: the batch button moves from between
  name and count to the row's right end (count stays inside the header);
  small left margin on the batch button so it doesn't touch the count text.
  `span.group-toggle` (▶/▼ glyph) gets `aria-hidden="true"` — `aria-expanded`
  conveys state instead.
- **Proposal `li`s:** `li.tabIndex = 0`; `aria-current="true"` on the active
  item (removed otherwise). Enter/Space handled by the delegated keydown
  handler below (they are not native buttons).
- **Focus restoration across re-renders:** `renderSidebar` rebuilds the whole
  list on every selection/expand/n-p change, which drops focus. Capture
  `document.activeElement` before `replaceChildren`; if it was a
  `.tree-journal-header` / `.proposal-item`, re-focus the node with the same
  `data-journal` / `data-index` after the rebuild (linear scan on dataset —
  journal names may contain quotes, so no `CSS.escape` selectors; same
  rationale as `closeErrorDetail`). Covers keyboard activation, n/p re-renders,
  and `loadProposals` refreshes uniformly. If the target is gone (e.g. group
  collapsed away), focus falls back to body naturally.
- **Tab bar semantics:** `tabBar` gets `role="tablist"` +
  `aria-label="Views"`; each tab button gets `id="tab-<name>"`, `role="tab"`,
  `aria-selected`. Arrow Left/Right/Home/End on the tab bar moves focus
  between tab buttons (manual activation — Enter/Space activates natively;
  avoids accidental `switchTab` → confirm-dialog trips on stray arrows).
  `#content` gets `role="tabpanel"` + `aria-labelledby="tab-<currentTab>"`
  (set in `renderSidebar`, which runs on every tab change).

### 2. Delegated Enter/Space dispatch (`main.js`)

Mirrors the existing delegated click dispatcher — one document-level listener,
no per-element wiring, works with re-renders:

```js
document.addEventListener('keydown', function (e) {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  var el = e.target.closest && e.target.closest('[data-action]');
  if (!el) return;
  var tag = e.target.tagName; // native controls already activate on Enter/Space
  if (tag === 'BUTTON' || tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'A') return;
  e.preventDefault(); // Space would scroll the page
  el.click();         // reuses the click dispatcher — no duplicated action logic
});
```

After the header→button and draft/error→button conversions, the only element
relying on this path is the proposal `li`. Interaction with the global
shortcut handler: Enter/Space are not in its key switch, and its
INPUT/TEXTAREA/SELECT guard still protects form fields. Focus restoration
(step 1) runs inside `renderSidebar` after the synthesized click.

### 3. Native-button conversions

- **Draft line (`review.js`):** `div.diff-line[data-action=edit]` →
  `button.diff-line` (keeps `data-action="edit"`, `data-field="synopsis"`,
  inline cursor/padding styles). The "Click to edit" hint div gets
  `id="draftEditHint"`; the button gets `aria-describedby="draftEditHint"` so
  SRs read the draft text plus the edit affordance (hint stays visible, not
  aria-hidden).
- **Error indicator (`sync.js::buildEntityCard`):** `span.error-indicator` →
  `button.error-indicator` with `aria-label` ("Show error details" / "Hide
  error details" from `state.expandedErrors[key]`) and `aria-expanded`
  (same source). `toggleErrorDetail` updates both attributes after toggling.
- **Error close (`sync.js`):** `span.error-close` → `button.error-close` with
  `aria-label="Close error details"`. `closeErrorDetail` re-focuses the card's
  indicator button after hiding the detail (the close button disappears with
  it — keyboard users would otherwise lose focus to body).

### 4. Shortcuts toggle (`index.html` + `ui.js`)

- `#shortcutToggle`: `aria-haspopup="true"`, `aria-controls="shortcutsDropdown"`,
  `aria-expanded="false"`.
- `#shortcutsDropdown`: `role="group"` + `aria-label="Keyboard shortcuts"`
  (aria-label on a plain div is not exposed; the group role makes it so).
- `ui.js::toggleShortcuts` sets `aria-expanded` from the dropdown's new
  visible state; `hideShortcuts` resets it to `"false"`.

### 5. Live regions (`index.html` + `ui.js` + `sync.js`)

- New persistent SR-only region in `index.html`:
  `<div id="srStatus" class="visually-hidden" role="status" aria-live="polite"></div>`.
  (Persistent container, not transient inserted nodes — SRs only announce
  changes inside a region that already exists.)
- `ui.js` exports `announce(message)`: clears then sets `#srStatus` text
  (clear-first re-announces identical messages).
- `sync.js::updateSyncPhaseHint` announces the phase text it writes to
  `.sync-empty-hint` (coarse: phase-level only, per decision 3).
- `ui.js::showCompletionSummary` announces the summary line
  ("Sync complete — N entities processed, …").
- `#loadingOverlay` gets `role="status"` — it is `display:none` while hidden,
  so its text ("Approving proposal…", revert progress) is announced only
  while visible; content is action-scoped, distinct from the sync-tab phase
  announcements, so no double-speak.

### 6. Input labels (`review.js`)

`aria-label` (minimal — visible labels would reflow the layout):
- `rel-type-input`: `'Relation type for ' + displayOwner`
- `rel-target-input`: `'Target entity for ' + displayOwner`
- Add form: `#newRelTarget` "Target entity name", `#newRelAction`
  "Relation action", `#newRelRelation` "Relation type", `#newRelAttitude`
  "Attitude".
- `#synopsisEditor` textarea: "Synopsis text".

### 7. CSS (`style.css`)

- `.visually-hidden` utility (standard clip pattern) for `#srStatus`.
- `.tree-journal-row { display:flex; align-items:center; }`;
  `.tree-journal-header` button reset: `background:none; border:none;
  font-family:inherit; text-align:left; flex:1;` (keeps existing flex/gap/
  padding/color/transition/hover rules).
- `button.diff-line` reset: `background:none; border:none; color:inherit;
  width:100%; text-align:left; cursor:pointer;` (font/padding from `.diff-line`).
- `.error-indicator` / `.error-close` button reset: `background:none;
  border:none; font-family:inherit;` (keep existing color/padding; the close
  span's inline `cssText` stays).
- Focus/press/disabled states:
  - `.btn:focus-visible { outline: 2px solid var(--amber); outline-offset: 2px; }`
  - `.btn:active { transform: translateY(0); }` (press feedback vs the hover lift)
  - `.btn:disabled { opacity: 0.5; cursor: default; transform: none; }` —
    placed after `.btn:hover` so it wins on equal specificity; the existing
    `.btn-regen-entity:disabled` (more specific) still overrides.
  - Row/inline focusables (inset outline so it isn't clipped):
    `.tab-btn:focus-visible, .tree-journal-header:focus-visible,
    .proposal-item:focus-visible, .error-indicator:focus-visible,
    .error-close:focus-visible, button.diff-line:focus-visible {
      outline: 2px solid var(--amber); outline-offset: -2px; }`

### Explicitly out of scope

- Focus trap on the loading overlay / shortcuts dropdown — neither contains
  interactive content; nothing to trap.
- Full ARIA tree pattern (treeitem/group/roving tabindex/arrow-key list nav) —
  user chose Tab + Enter/Space.
- Per-entity-card live announcements — user chose coarse phase + completion.
- `M22` datalist staleness, `M25-M27` (fonts/responsive/tokens) — separate
  audit items.

## Files to modify

| File | Changes |
|---|---|
| `kanka_wiki_updater/review/web/templates/index.html` | shortcut-toggle ARIA, dropdown group role/label, overlay `role="status"`, `#srStatus` region |
| `kanka_wiki_updater/review/web/static/js/tree.js` | header→button + row wrapper, `aria-expanded`, li `tabIndex`/`aria-current`, focus restoration, tablist/tab/tabpanel + arrow keys |
| `kanka_wiki_updater/review/web/static/js/main.js` | delegated Enter/Space keydown dispatch |
| `kanka_wiki_updater/review/web/static/js/review.js` | draft-line button + `aria-describedby`, input aria-labels |
| `kanka_wiki_updater/review/web/static/js/sync.js` | error indicator/close → buttons + labels/`aria-expanded`, focus return on close, phase-hint announce |
| `kanka_wiki_updater/review/web/static/js/ui.js` | `announce()` export, shortcuts `aria-expanded` wiring, completion-banner announce |
| `kanka_wiki_updater/review/web/static/css/style.css` | `.visually-hidden`, button resets, row wrapper, focus-visible/active/disabled |
| `tests/test_review/test_review_web.py` | new `TestAccessibility` source-assertion tests |

## Reuse

- Delegated click dispatcher (`main.js`, `closest('[data-action]')`) — the
  keyboard path calls `el.click()` into it; zero duplicated action logic.
- `makeEl`/`appendTextWithBreaks` (`util.js`) for all new DOM (buttons work —
  text goes via textContent/text nodes).
- `state.expandedErrors` as the existing source of truth for indicator
  expanded state (`sync.js`).
- Existing test pattern: `TestNewlineEscaping._get_js` / `JS_MODULES`
  concatenation + source-string assertions — extend with a11y assertions.
- `tests/js/helpers/dom-stubs.js` already stubs `focus()`/`classList` if bun
  coverage is ever needed (not required for this pass).

## Steps

- [x] 1. GitNexus `impact` (upstream) on `renderSidebar`, `toggleErrorDetail`,
      `closeErrorDetail`, `updateSyncPhaseHint`, `showToast` — note: the JS
      index is stale (references pre-split `app.js`), so treat results as
      advisory; the grep-verified surfaces are documented above.
- [x] 2. `tree.js`: header→button + `.tree-journal-row` wrapper (batch button
      sibling), `aria-expanded`, `group-toggle` aria-hidden, li `tabIndex` +
      `aria-current`, focus restoration in `renderSidebar`, tablist/tab
      semantics + arrow-key focus movement, `#content` tabpanel attrs.
- [x] 3. `main.js`: delegated Enter/Space keydown dispatch (snippet in §2).
- [x] 4. `review.js`: draft-line → `button.diff-line` + `aria-describedby`
      hint; aria-labels on relation inputs + synopsis textarea.
- [x] 5. `sync.js`: error indicator/close → buttons with labels +
      `aria-expanded`; `toggleErrorDetail` attribute update; `closeErrorDetail`
      focus return to indicator; `updateSyncPhaseHint` announce.
- [x] 6. `ui.js`: `announce()` export; shortcuts `aria-expanded` in
      `toggleShortcuts`/`hideShortcuts`; completion-summary announce.
- [x] 7. `index.html`: shortcut-toggle ARIA trio, dropdown group role/label,
      overlay `role="status"`, `#srStatus` region.
- [x] 8. `style.css`: all CSS changes from §7.
- [x] 9. Tests: `TestAccessibility` in `tests/test_review/test_review_web.py`
      (index.html ARIA trio + srStatus; tree.js `aria-expanded`/`tabIndex`/
      `tree-journal-row`/tablist; main.js keydown dispatch; ui.js announce +
      aria-expanded; sync.js error-button labels + announce; review.js
      aria-labels/describedby). Keep `test_no_inline_onclick_handlers` green.
- [x] 10. `ruff check .` + `ruff format .`; `pytest tests/test_review/`;
      `bun test`; GitNexus `detect_changes` before commit (AGENTS.md).

## Verification

- `pytest tests/test_review/test_review_web.py` — new + existing tests pass.
- `bun test` green (no new JS tests required; sanity).
- Manual, keyboard-only (launch `python -m kanka_wiki_updater.review.web`):
  - Tab order: tab bar → journal headers → proposal items → action bar;
    visible amber focus ring everywhere (`:focus-visible`).
  - Enter/Space on a journal header expands/collapses; Space does not scroll
    the page; focus stays on the header after re-render.
  - Enter/Space on a proposal item selects it; focus restored after
    renderSidebar rebuild; `aria-current` follows the active item.
  - Arrow keys move focus across the three tab buttons; Enter activates
    (tab switch still respects the unsaved-edit confirm).
  - Draft line: Tab reaches it, Enter starts edit; SR reads draft text +
    "Click to edit" description.
  - Error card: Enter on ⚠ opens detail (`aria-expanded` flips), ✗ closes and
    returns focus to ⚠.
  - Shortcuts toggle: `aria-expanded` flips open/close; Escape closes.
  - Screen-reader spot check (NVDA/VoiceOver or axe DevTools): toast, loading
    overlay, `#srStatus` phase + completion announcements during a sync run;
    relation inputs announce their labels.
  - Batch-approve button still works by mouse and keyboard (now a row sibling);
    layout check: count text and Approve-all button don't collide.