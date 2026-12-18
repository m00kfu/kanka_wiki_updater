# Design-token cleanup, self-host fonts, responsive decision (M25–M27, token drift)

UI audit item 15 — final polish cluster from `.docs/ui-audit-2026-12-17.md`.
Predecessors already shipped: M23 accessibility (`d6b8c0b`), M24 contrast (`cf21c31`),
items 12–14 (dead-UI wire-or-remove, sync-panel incremental, quick wins).

## Context

Three audit findings remain open, plus verified token drift:

- **M25 — Google Fonts `@import`** (`static/css/style.css:1`). Every page load of a
  localhost tool phones `fonts.googleapis.com`; render-blocking; offline/LAN degrades to
  fallbacks with layout shift. Families: Playfair Display 600/700 (header h1 via
  `--font-display`), Source Sans 3 400/500/600/700 (body via `--font-body`). Fallback
  stacks already live in those tokens. No `static/fonts/` directory exists yet.
- **M26 — no responsive behavior.** Zero `@media` queries in the 1014-line stylesheet.
  `.sidebar` fixed `width: 300px; flex-shrink: 0` (`:82-89`); `.action-bar` no `flex-wrap`
  (`:415-423`); `.diff-columns` two-column grid (`:236`); body `overflow: hidden` clips on
  narrow viewports.
- **M27 — inline styles scattered across HTML and JS.** `templates/index.html`: inline
  styles on `#saveEditBtn`/`#cancelEditBtn` (padding/font-size), `#syncIndicator` (fully
  inline incl. hardcoded `rgba(196,136,58,.07)` — while `style.css:612` also styles its
  spinner: split ownership), `#regenerateBtn` (`display:none`), bare `flex:1` spacer div.
  JS `style.cssText`: 25 call sites — `review.js` ×17, `sync.js` ×3, `tree.js` ×3
  (`:250,254,272`), `diff.js` ×1 (`:78`), `ui.js` ×1 (`:147`; audit's `ui.js:109` ref is
  stale). Colors mostly use `var(--…)` tokens; padding/font-size/layout values are
  hardcoded strings (incl. a hardcoded `font-size:16px` pair in `review.js`).
- **Token drift (verified):**
  - Unused tokens: `--fs-md`, `--fs-lg` (0 uses). All other `:root` tokens used
    (`--fs-xs` ×24, `--fs-sm` ×10, `--fs-base` ×6, `--lh-tight` ×11, `--lh-base` ×4,
    `--lh-relaxed` ×2, `--surface-hover` ×2, `--amber-dim` ×4).
  - Hardcoded accent tints duplicate tokens ~15×: amber `rgba(196,136,58,…)` ×6
    (`:130,411,505,756` + HTML/JS), green `rgba(106,171,115,…)` ×4 (`:158,230,299`),
    red `rgba(212,96,90,…)` ×5 (`:231,301,386,740`), yellow `rgba(201,162,64,…)` ×3
    (`:300,377`), surface `rgba(19,21,25,.92)` (`:418`), bg `rgba(12,13,16,.88)` (`:591`).
  - **Orphan value:** `rgba(255,183,60,.15)` (`:370`, `.badge-new` background) matches no
    token — amber is `(196,136,58)`, yellow is `(201,162,64)`. True drift.
  - Repeated fluid-type strings bypass the scale: `clamp(0.813rem, 0.75rem + 0.2vw,
    0.875rem)` ×12, `clamp(1.125rem, 1.05rem + 0.4vw, 1.375rem)` ×2.
  - `.rel-save-btn` (`:341-346`): `font-size: 11px !important`, `padding … !important`,
    `color: #0c0d10` (hardcoded `--bg`).

## Decisions (confirmed with user 2026-12-17)

1. **Fonts: self-host woff2** under `static/fonts/` (item title intent confirmed).
2. **Responsive: document desktop-only.** No media queries; add an acknowledging comment
   + README note.
3. **Cleanup: full.** Tokenize all drift; promote ALL inline styles (HTML + all 25 JS
   `cssText` sites) to named classes.

## Approach

### Phase 1 — Self-host fonts (M25)

1. Fetch the Google Fonts `css2` URL (with a woff2-capable User-Agent) to get the
   `fonts.gstatic.com` woff2 URLs; download the **latin-subset** files into
   `kanka_wiki_updater/review/web/static/fonts/`.
   **Executed deviation:** Google serves the *same variable file* for every requested
   weight of both families (verified: one URL per family across 600/700 and
   400/500/600/700; fontTools confirms wght axes Playfair 400–900, Source Sans 3
   200–900). So it's 2 variable woff2 files (~67 KB total), not 6 statics — and this is
   byte-identical to what the current `@import` delivers to modern browsers, so rendering
   matches exactly. Declared `@font-face` ranges use the file's real axis ranges.
2. Add `static/fonts/OFL.txt` — both families are SIL Open Font License 1.1, which
   requires the license + copyright notice to be bundled with redistributed fonts.
3. Replace the `@import` (style.css:1) with six `@font-face` blocks: `font-display: swap`,
   per-file `font-weight`, `unicode-range` latin. Keep `--font-display`/`--font-body`
   fallback stacks unchanged. Non-latin text falls through to the fallback stacks.

### Phase 2 — Token drift cleanup (style.css)

4. Add fluid-type tokens and replace the repeated literals.
   **Executed deviation:** a full scan found more clamping than the audit captured — 37
   clamp lines total, including 5 further repeated patterns that already reference scale
   tokens as ceilings. Tokenized every pattern repeated ≥2× (35 sites, 5 tokens):
   `--fs-fluid-sm` (×20, incl. the ×2 `var(--fs-sm)`-ceiling variant — identical value),
   `--fs-fluid-body` (×6), `--fs-fluid-label` (×4), `--fs-fluid-control` (×3),
   `--fs-fluid-lg` (×2). The 2 single-use clamps (`.proposal-header h2` :184,
   `.badge-new-type` :381) stay inline.
5. Delete dead token `--fs-md` (0 uses — confirmed). **Keep `--fs-lg`:** the earlier
   "0 uses" count was a grep bug (`var(--lg)` vs `var(--fs-lg)`); it is the ceiling of the
   `.proposal-header h2` clamp (:184).
6. Replace raw accent tints with `color-mix(in srgb, var(--accent) N%, transparent)`
   (equivalent channel math; requires Chrome 111+/FF 121+/Safari 16.2+ — fine for a
   localhost tool):
   - amber tints (`:130,411,505,756`), green (`:158,230,299`), red (`:231,301,386,740`),
     yellow (`:300,377`) at their existing alphas (.07/.08/.12/.15).
   - surface `:418` → `color-mix(in srgb, var(--surface) 92%, transparent)`;
     bg `:591` → `color-mix(in srgb, var(--bg) 88%, transparent)`.
   - **Orphan `:370`** (`.badge-new`) → `color-mix(in srgb, var(--amber) 15%, transparent)`
     — intentional minor visual change (badge tint becomes true amber instead of the
     drifted bright yellow).
   - Leave alone: neutral white-alpha overlays (`rgba(255,255,255,.02/.03)`, `:701,719`),
     black shadow (`:566`), and the already-tokenized `--amber-dim`.
   **Executed deviation:** 22 sites converted, not ~15 — the first scan was truncated;
   found 3 more accent tints (`.error-indicator:hover` red 10%, `.error-detail` red 5%,
   `ul.journal-children .proposal-item.active` amber 6%) and also converted the
   `--amber-dim` token *definition* itself to `color-mix(in srgb, var(--amber) 12%,
   transparent)` so the tint tracks `--amber` instead of duplicating its literal.
   Final state: 22 color-mix sites; only the 3 planned neutrals remain as rgba.
7. `.rel-save-btn` (`:341-346`): `color: #0c0d10` → `var(--bg)`; `font-size: 11px
   !important` → `var(--fs-xs)` (12px — scale-consistent, negligible change; intentional);
   drop the `!important`s if the cascade allows (`.relation-card .rel-save-btn` already
   outranks `.btn`; verify no `.btn` rules re-assert padding/size later in the file).

### Phase 3 — Document desktop-only (M26)

8. Add a header comment in `style.css`: layout is desktop-only by design (fixed sidebar,
   no breakpoints); narrow viewports clip by constraint, not oversight.
9. Add a one-line note to `README.md` (and AGENTS.md gotchas if it fits naturally).

### Phase 4 — Inline styles → classes (M27)

10. `templates/index.html`:
    - `#saveEditBtn`/`#cancelEditBtn` inline `padding:4px 12px;font-size:12px` → new
      `.btn-sm` class (padding `4px 12px`, font-size `var(--fs-xs)`).
    - `#syncIndicator` fully inline → `.sync-indicator` class owning everything:
      `display:none` default, `.sync-indicator.visible { display:flex }`, background
      `color-mix(in srgb, var(--amber) 7%, transparent)`, border-bottom amber, padding
      `6px 24px`, font-size `var(--fs-xs)`, color amber, `align-items:center;gap:8px`.
      Spinner size override (`width/height:14px;border-width:2px`) merges into the existing
      `#syncIndicator .loading-spinner` rule (`:612`) → retarget to
      `.sync-indicator .loading-spinner`. JS `ui.js updateSyncIndicator()` (:162-177)
      switches `classList.toggle('visible', …)` instead of `style.display`.
    - `#regenerateBtn` `style="display:none"` → `hidden` attribute; `review.js:460`
      `regenBtn.style.display = …` → `regenBtn.hidden = …`.
    - `<div style="flex:1"></div>` spacer → `.action-bar-spacer` class
      (`flex:1`), placed next to the `.action-bar-wrapper` rule.
    **Executed deviation:** also converted 4 raw `#0c0d10` literals outside `:root`
    (`.btn-primary`, `.toast-success`, `.toast-warning`, green action-button rule) to
    `var(--bg)` — same token-drift class as M25. `#fff` (white-on-red/accent contrast)
    kept raw: deliberate, no white token exists.
11. JS `cssText` → classes (25 sites). New/extended classes in style.css:
    - Shared status icons — `review.js:154,158` and `tree.js:250,254` (identical pattern):
      `.status-icon-ok` (color `--green`, weight 700) / `.status-icon-no` (`--red`).
    - `review.js:144,167` rel type/kind spans (`font-weight:400;color:var(--text-dim);
      font-size:16px`) → `.rel-meta-label`, font-size `var(--fs-base)` (removes the
      hardcoded 16px).
    - Small action buttons — `review.js:188` (regen proposal), `:223` (trunc), `:262`
      (retry): reuse `.btn-sm`; the trunc/retry `margin-left:12px` goes on a shared
      `.btn-sm-gap` (or fold into one `.proposal-subaction-btn` — implementer picks one
      consistent naming scheme).
    - `review.js` remainder: `:185` regen wrap → `.regen-wrap`; `:265` error detail →
      `.error-detail`; `:310` draft line → `.draft-line`; `:318` gen button → `.btn-sm`
      (+ `margin-top:8px` variant); `:323` click hint → `.click-hint`; `:367` new badge →
      `.new-badge`; `:382/388` save/delete buttons → `.btn-sm` + `.ml-auto`-style class;
      `:394` attitude label → `.attitude-label`; `:451` status div → `.proposal-status`.
    - `sync.js`: `:53` close button → `.sync-close-btn`; `:122/125` idle hints →
      `.sync-idle-hint`/`.sync-idle-sub`. `sync.js:45,565-566,582` expand/collapse
      toggles → `.open`/`.hidden` class or `hidden` attribute (behavior identical).
    - `tree.js:272` empty state → `.tree-empty`; `diff.js:78` indent line →
      `.diff-indent-line`; `ui.js:147` review button `margin-left:12px` → reuse the
      shared `.btn-sm-gap` class.
    - **Keep inline (legitimate dynamic values):** `tree.js:99`
      `progressFill.style.width = pct + '%'` — data-driven, not styling.
   **Executed deviations (all 25 sites promoted; `node --check` clean on every file):**
   - `.error-detail` name was already taken by the sync-tab variant (sync.js:44, different
     geometry) → the review-banner detail became `.llm-error-detail`.
   - Relation Delete button got `.rel-delete-btn` (2px 10px / `--fs-xs`, mirrors
     `.rel-save-btn`) instead of `.btn-sm` + margin class — `.btn-sm` would have rendered
     the Save/Delete pair asymmetrically (4px 12px vs 2px 10px).
   - review.js:367 badge `margin-left:4px` folded into the existing single-use
     `.badge-new-type` rule rather than a new `.new-badge` class.
   - tree.js empty state keeps `empty-state` + adds `tree-empty` padding modifier
     (was a full class replacement in the plan).
   - sync.js expand/collapse toggles use the `hidden` property (`detail.hidden = …`),
     not a class — behavior identical; `test_review_web.py:3159` asserts the old
     `style.display` string and gets re-pointed in step 9.
   - Save-button show/hide also moved to `hidden` (plan only listed regenerateBtn).
   - px→token mapping: 13px→`--fs-fluid-sm`, 11px→`--fs-fluid-control` (or `--fs-xs`
     via `.btn-sm`), 14px→`--fs-sm`, 16px→`--fs-base`, 12px→`--fs-xs` — all scale-consistent.
12. Update `tests/test_review/test_review_web.py` — it fetches `/static/js/*.js` and
    asserts source contents (`:809-1053`); re-point any assertions referencing changed
    `cssText` strings or moved classes.

## Files to modify

- `kanka_wiki_updater/review/web/static/css/style.css` — @font-face, tokens, tints,
  desktop-only comment, new classes
- `kanka_wiki_updater/review/web/templates/index.html` — inline styles → classes/attrs
- `kanka_wiki_updater/review/web/static/js/{review,sync,tree,diff,ui}.js` — cssText →
  classes (25 sites); `ui.js` indicator toggle; `review.js` hidden attr
- `kanka_wiki_updater/review/web/static/fonts/` — NEW: 6 woff2 + `OFL.txt`
- `README.md` — desktop-only note
- `tests/test_review/test_review_web.py` — re-point source assertions

## Reuse

- Fallback stacks already tokenized: `--font-display`, `--font-body` (`style.css:36-38`)
- Existing tint-token pattern to generalize: `--amber-dim` (`:17`)
- Existing `#syncIndicator .loading-spinner` rule (`:612`) — merge ownership, retarget
- `makeEl`/DOM builders in `static/js/util.js` for class-based element creation
- `.btn-retry-entity` (`:727-735`) shows the house pattern for small semantic button
  classes

## Steps

- [x] 1. Download latin woff2 files + write `static/fonts/OFL.txt` (2 variable files + OFL.txt + provenance README.md)
- [ ] 2. Replace `@import` with `@font-face` blocks (`font-display: swap`)
- [x] 3. Fluid-type tokens: 5 tokens, 35 clamp sites replaced; `--fs-md` deleted, `--fs-lg` kept (in use)
- [x] 4. 22 accent/surface/bg tints → `color-mix()` (incl. `--amber-dim` definition); orphan `:370` fixed
- [ ] 5. `.rel-save-btn`: token colors, `--fs-xs`, drop `!important`s if cascade allows
- [ ] 6. Desktop-only comment in style.css + README note
- [x] 7. index.html: `.btn-sm`, `.sync-indicator`(+`.visible`), `hidden` attr, `.action-bar-spacer`; `ui.js`/`review.js` toggles updated (+4 `#0c0d10` hex drifts fixed)
- [x] 8. All 25 JS `cssText` sites promoted to classes; dynamic width kept inline; `hidden` used for show/hide toggles (see deviations above)
- [x] 9. Re-pointed `tests/test_review/test_review_web.py`: draft-line assertion → `makeEl('button', 'diff-line draft-line')`; error-expansion assertion → `detail.hidden = !isExpanded;` (M27 note added to both docstrings/comments)

## Verification

- `bun test` — pure-logic regression (tests/js/)
- `pytest tests/test_review/` — full suite; re-pointed assertions pass
- Manual at http://127.0.0.1:5555: New/Reviewed/Sync tabs render; edit-banner Save/Cancel
  styled; sync indicator appears/disappears during a sync run; relation editor save/
  delete buttons; diff tabs; tree badges; narrow window (clips — documented constraint)
- Fonts: DevTools Network shows **no** `fonts.googleapis.com`/`fonts.gstatic.com`
  requests; `document.fonts.check('600 16px "Playfair Display"')` and
  `document.fonts.check('400 16px "Source Sans 3"')` true after load; header renders serif
- Intentional visual deltas to eyeball: `.badge-new` tint (true amber), save button
  11px→12px, rel-meta spans 16px→16px-equivalent via `--fs-base`

## Risks / notes

- `color-mix()` needs Chrome 111+/FF 121+/Safari 16.2+ — acceptable for localhost tool.
- Font download needs network access at implementation time (curl or fetch of the css2
  API response).
- OFL redistribution requires the bundled license file — don't skip `OFL.txt`.
- Some `cssText` sites build strings conditionally; preserve conditional logic, only move
  the static parts to classes.