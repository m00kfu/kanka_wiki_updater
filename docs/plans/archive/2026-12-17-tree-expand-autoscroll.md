# Auto-scroll sidebar tree on group expand

## Context

The left sidebar journal tree (`.sidebar-list`) groups proposals by journal and each
group can be expanded/collapsed. `renderSidebar()` rebuilds the whole list on every
toggle and restores the previous `scrollTop` (tree.js:273-278, 314) so the viewport
does not jump on clicks.

Consequence: when the user expands a group near the **bottom** of the sidebar (e.g.
the last tree), the group header stays put but the newly rendered children
(`<ul class="journal-children">`) extend **below the fold** — nothing visible appears
to happen, and the user must manually scroll down to see the expanded list.

Goal: after expanding a journal group, auto-scroll the sidebar list so the expanded
children are visible. Applies to any group whose expanded list would fall below the
visible area (the "last tree" case is the common instance); groups already fully
visible must not cause a scroll jump. Collapse needs no change (content only shrinks;
the existing clamp in renderSidebar handles it).

## Approach

Add a small helper in `tree.js` and call it from `toggleJournalGroup` right after
`renderSidebar()`, only when the group was just expanded.

`toggleJournalGroup` (tree.js:78-88) currently: mutate `expanded` → `saveTreeState()`
→ `renderSidebar()`. The `idx === -1` branch means "was collapsed, now expanded".

New helper `revealExpandedGroup(journalName)`:

1. Find the group by **linear scan** over `.tree-journal-group` elements comparing
   `header.dataset.journal === journalName` — no CSS-selector construction from the
   journal name (names may contain quotes; same pattern as the M23 focus-restoration
   code in `renderSidebar`, tree.js ~296-340).
2. Get the group's `<ul class="journal-children">` and the scroll container
   `.sidebar-list` (`overflow-y: auto`, style.css:128). If either is missing → no-op.
3. Geometry via `getBoundingClientRect()` of both elements (rect-relative math avoids
   `offsetTop`/`offsetParent` pitfalls with nested static elements).
4. Scroll rules (instant, consistent with the existing `list.scrollTop = restoreScrollTop`):
   - If the ul's bottom is already within the list viewport → **do nothing** (no jump
     for groups already fully visible).
   - If the ul **fits** in the viewport: scroll down the minimum amount so its bottom
     edge aligns with the viewport bottom.
   - If the ul is **taller than the viewport**: align the ul's top with the viewport
     top so the head of the expanded list is shown (rather than an unreadable tail).
   - Never scroll **up** (clamp delta ≥ 0); clamp final `scrollTop` to
     `[0, scrollHeight - clientHeight]`.

Wiring in `toggleJournalGroup`:

```js
export function toggleJournalGroup(journalName) {
  var expanded = getCurrentExpanded();
  var idx = expanded.indexOf(journalName);
  if (idx === -1) {
    expanded.push(journalName);
  } else {
    expanded.splice(idx, 1);
  }
  saveTreeState();
  renderSidebar();
  if (idx === -1) revealExpandedGroup(journalName); // just expanded → reveal children
}
```

Keyboard toggles (Enter/Space on the header button) synthesize a click through the
delegated dispatcher (`main.js:253-254`), so they hit the same path automatically.

Blast radius (GitNexus `impact toggleJournalGroup`, upstream): **LOW** — only
`main.js` calls it.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/tree.js` — add `revealExpandedGroup()`;
  call it from `toggleJournalGroup()` after `renderSidebar()`.
- `tests/test_review/test_review_web.py` — new source-assertion tests (repo pattern
  for sidebar behavior; the bun DOM stubs in `tests/js/helpers/dom-stubs.js` have no
  geometry, so no pure-JS test is feasible for the scroll math).

## Reuse

- Existing linear-scan-by-`dataset` pattern from `renderSidebar`'s focus restoration
  (tree.js ~296-340) — avoids selector injection via quoted journal names.
- Existing scroll-restore code in `renderSidebar` (tree.js:273-278, 314) stays
  untouched; the helper runs after it and only adjusts when needed.
- `makeEl`/DOM-API conventions: plain `var`/loops, no arrow functions in tree.js
  (match file style).

## Steps

- [x] Run `impact({target: "toggleJournalGroup"})` before editing (done during
      planning: LOW, single caller `main.js`).
- [x] Implement `revealExpandedGroup(journalName)` in tree.js per the rules above.
- [x] Call it from `toggleJournalGroup` after `renderSidebar()`, gated on
      `idx === -1` (just expanded).
- [x] Add tests in `tests/test_review/test_review_web.py` (mirror
      `TestSidebarScrollPreservation` style): helper exists; `toggleJournalGroup`
      calls it **after** `renderSidebar()` (index-order assertion); lookup uses
      `dataset.journal` comparison (no selector interpolation); oversized-list
      top-alignment branch present.
- [x] `ruff check .` + `ruff format .`
- [x] `pytest tests/test_review/` and `bun test` (regression only — no new JS test).
- [x] Manual: `python -m kanka_wiki_updater.review.web` → expand the last journal
      group at the bottom of the sidebar → list scrolls into view; expand a
      mid-list group that is already fully visible → no jump; collapse → unchanged;
      Enter-key toggle behaves the same.
- [ ] After commit: refresh GitNexus index (`node .gitnexus/run.cjs analyze`) and run
      `detect_changes()` to confirm scope.

## Verification

1. `pytest tests/test_review/test_review_web.py` — new + existing sidebar assertions pass.
2. `bun test` — frontend pure-logic suite unaffected.
3. `ruff check .` clean.
4. Manual check in the web UI as listed in Steps (bottom-group expand scrolls into
   view; fully-visible expand does not jump; collapse unaffected).