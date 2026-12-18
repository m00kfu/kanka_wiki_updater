# Tree expand: keep the journal header at the top (reveal-at-top)

## Context

Follow-up feedback on the shipped auto-scroll feature (commit `1d5bacc`, plan
`docs/plans/archive/2026-12-17-tree-expand-autoscroll.md`). User said
(m00177): "When expanding a journal entry it should leave the journal entry
visible at the top instead of scrolling past it".

`revealExpandedGroup()` in
`kanka_wiki_updater/review/web/static/js/tree.js:101` reveals the expanded
group's children, but both branches can scroll the group's own header off the
top of the sidebar viewport:

- **Oversized children** (`ul.offsetHeight > listEl.clientHeight`):
  `delta = relTop` aligns the *children's head* with the viewport top — the
  header (directly above the `ul`) lands exactly one header-height above the
  viewport top, i.e. fully scrolled past.
- **Children fit**: `delta = relBottom - listEl.clientHeight` bottom-aligns the
  children. Post-scroll header position is
  `clientHeight - ulHeight - headerHeight - margin`, which goes negative when
  the children nearly fill the viewport — the header is partially scrolled past.

Desired end state: after expanding, the journal's header sits at the top of the
sidebar viewport with its children below it.

## Approach

Replace the two-branch reveal logic with a single target: bring the group's
**header** to the top of the list viewport.

Rules (unchanged where noted):

1. No-op when the children are already fully inside the list viewport
   (`relUlBottom <= listEl.clientHeight`) — keeps the approved "no scroll jump
   when nothing is hidden" gate. (Consequence: expanding a fully-visible group
   leaves the header wherever it is instead of moving it to the top; accepted —
   nothing is hidden, so no jump is warranted.)
2. Otherwise `delta = relHeaderTop` (header's top relative to the viewport) —
   one scroll target for both cases; the oversized/fits distinction disappears.
3. Never scrolls up: `delta <= 0 → return`. Covers the header-already-at-top
   case (delta 0 → desired state already holds; scrolling down would push the
   header off the top, which the user explicitly does not want) and the
   header-above-fold edge case.
4. Final `scrollTop` clamped to `[0, maxScroll]`. Physically forced case: the
   last journal with children shorter than the viewport — there is not enough
   content below to push the header to the top, so the clamp settles it as low
   as possible while remaining visible with children fully visible (same result
   as today's minimum-reveal).

Geometry stays rect-relative (`getBoundingClientRect` deltas vs the list rect),
lookup stays the `dataset.journal` linear scan (no selector interpolation).

New `revealExpandedGroup` body (comment block above it rewritten to match):

```js
function revealExpandedGroup(journalName) {
  var sidebar = document.getElementById('sidebar');
  var listEl = sidebar ? sidebar.querySelector('.sidebar-list') : null;
  if (!listEl) return;

  // Linear scan by dataset — no CSS-selector construction from the journal
  // name (names may contain quotes; same pattern as the focus restoration in
  // renderSidebar).
  var groups = listEl.querySelectorAll('.tree-journal-group');
  for (var i = 0; i < groups.length; i++) {
    var header = groups[i].querySelector('.tree-journal-header');
    if (!header || header.dataset.journal !== journalName) continue;
    var ul = groups[i].querySelector('ul.journal-children');
    if (!ul) return; // no children rendered — nothing to reveal

    // Geometry relative to the list viewport (rect-relative math avoids
    // offsetTop/offsetParent pitfalls with nested static elements).
    var headerRect = header.getBoundingClientRect();
    var listRect = listEl.getBoundingClientRect();
    var ulRect = ul.getBoundingClientRect();
    var relHeaderTop = headerRect.top - listRect.top;
    var relUlBottom = ulRect.bottom - listRect.top;
    if (relUlBottom <= listEl.clientHeight) return; // children already fully visible

    var delta = relHeaderTop; // bring the journal's own header to the viewport top
    if (delta <= 0) return; // already at/above the top — never scroll up

    var maxScroll = listEl.scrollHeight - listEl.clientHeight;
    listEl.scrollTop = Math.max(0, Math.min(listEl.scrollTop + delta, maxScroll));
    return;
  }
}
```

Also tweak the `toggleJournalGroup` call-site comment
(tree.js:86-88) to say the expanded group's header is brought to the top.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/tree.js` — `revealExpandedGroup()`
  (lines ~93-137 incl. comment block) + call-site comment in
  `toggleJournalGroup()`.
- `tests/test_review/test_review_web.py` — `TestSidebarExpandAutoScroll`.

## Reuse

- Existing `revealExpandedGroup()` scaffolding: dataset linear scan,
  rect-relative geometry, `Math.max(0, Math.min(..., maxScroll))` clamp,
  `delta <= 0` guard — all kept, only the scroll-target computation changes.
- Existing `TestSidebarExpandAutoScroll` class and its `_get_js` helper; only
  `test_reveal_scroll_rules` changes. `test_expand_calls_reveal_after_render`
  and `test_reveal_lookup_avoids_selector_injection` remain valid as-is.
- Manual verification reuses the Playwright script pattern from the previous
  plan (`.venv/bin/python -m kanka_wiki_updater.review.web`, real data).

## Steps

- [x] 1. Run `impact({target: "revealExpandedGroup"})` before editing (expect:
      only caller is `toggleJournalGroup`).
- [x] 2. Rewrite `revealExpandedGroup()` + its comment block in tree.js per the
      rules above; tweak the `toggleJournalGroup` call-site comment.
- [x] 3. Update `test_reveal_scroll_rules` in
      `tests/test_review/test_review_web.py`: assert the new strings
      (`var delta = relHeaderTop;`, `relHeaderTop = headerRect.top -
      listRect.top`, `relUlBottom <= listEl.clientHeight`,
      `if (delta <= 0) return;`, `Math.min(listEl.scrollTop + delta, maxScroll)`)
      and assert the old rule strings are GONE
      (`delta = relBottom - listEl.clientHeight`,
      `ul.offsetHeight > listEl.clientHeight` not in js). Update the class
      docstring.
- [x] 4. `ruff check .` + `ruff format --check kanka_wiki_updater tests`.
- [x] 5. `pytest tests/test_review/` and `bun test` (regression only).
- [x] 6. Manual Playwright check against real data:
      - (a) last journal with tall children: expand → header exactly at
        viewport top, first screenful of children visible;
      - (b) mid-list journal, children fit: expand → header at viewport top;
      - (c) group whose children are already fully visible: expand → no scroll
        jump;
      - (d) last journal with short children: expand → header clamped as low as
        possible, still visible, children fully visible;
      - (e) collapse → position preserved (unchanged behavior);
      - (f) keyboard toggle (Enter on header) → same as click.
- [ ] 7. `detect_changes()` before commit; commit only the two files;
      `node .gitnexus/run.cjs analyze`; commit AGENTS.md stats bump if the
      analyze run updates it.

## Verification

- `pytest tests/test_review/` green (incl. updated `TestSidebarExpandAutoScroll`).
- `bun test` green.
- Manual scenarios (a)-(f) above pass against the live server.
- `detect_changes` post-commit reports no unexpected scope.