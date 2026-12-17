# Wire-or-remove dead UI (UI audit item 12: M16, M17, M22, dead CSS)

## Context

Item 12 of the recommended fix order in `.docs/ui-audit-2026-12-17.md`: dead or
unreachable UI surfaces accumulated — an edit-mode banner whose buttons can never
be reached (M16), a background-sync indicator with zero callers plus no
page-load reattach to a running job (M17), per-type entity datalists created but
never populated/referenced plus a startup-once entity cache that goes stale after
new entities exist (M22), and four grep-verified dead CSS blocks plus a
`diff-keep` class with no CSS rule. Goal: keep the UI honest — wire what is worth
keeping, delete what is not, and leave no half-dead surface behind.

All line numbers verified against current sources (2026-12-17); audit findings
still reproduce. **User decisions confirmed: M16 wire · M17 wire + reattach ·
M22 full audit triggers · dead CSS remove.**

## Findings (verified)

### M16 — edit-mode banner (index.html:15-20, style.css:500-508) → WIRE
- Markup exists with Save/Cancel buttons; buttons ARE wired in
  `main.js:303-304` (`saveEditBtn` → `saveEdit`, `cancelEditBtn` →
  `cancelEditGuarded`), but nothing ever toggles `.visible` / `display`, so the
  banner is never shown → buttons unreachable.
- Current edit flow works only implicitly: Approve/Reject auto-save dirty edits
  (H3), Escape cancels. No explicit, visible save/cancel affordance.
- `editingField` transitions are exactly three (grep-verified): set only in
  `startEdit` (actions.js:461), cleared only in `saveEdit` success (actions.js:493)
  and `cancelEdit` (actions.js:507). All `cancelEdit` callers guard on
  `state.editingField` first.
- Banner is static markup outside `#content`, so a class toggle survives every
  `renderContent()` re-render; `.edit-mode-banner.visible { display: flex }`
  already exists in CSS.

### M17 — sync indicator (ui.js:129-146, index.html:21-25, style.css:619) → WIRE + REATTACH
- `updateSyncIndicator()` has zero callers; markup + spinner CSS exist.
- `initApp` (main.js:409-421) never queries `/api/sync/status`, so reloading
  during a sync leaves the UI unaware: no indicator, no stream, no reattach.
- `/api/sync/status` returns `{active, jobs:[{job_id, status, started_at, ...}]}`
  (routes_sync.py:92-118). `started_at` is `time.time()` **Unix seconds**
  (sync_orchestrator.py:246) — multiply by 1000 for the client-side elapsed
  timer, which compares against `Date.now()` (sync.js `startElapsedTimer`).
- `connectSyncStream(jobId)` (sync-stream.js:52) is exported and does
  close-before-open — safe to call on reattach. Server replays buffered frames
  on connect, so a reattached client catches up on `entity_progress`.
- Existing 5 s timer `setInterval(updateStats, 5000)` (main.js:424) is the
  natural indicator refresh tick (keeps entity count fresh; hides when idle;
  ≤5 s lag on transitions is acceptable for a background indicator).
- Caveat to document in code: job dicts carry no type field, so reattach cannot
  distinguish a main sync from a running journal-retry job; adopting either as
  `currentSyncJob` is acceptable (retries are short and rare).

### M22 — entity datalists (datalists.js, actions.js, sync-stream.js) → REMOVE per-type + WIRE refresh
- Four per-type datalists (`charactersEntityDatalist` etc., datalists.js:10-15)
  are created in the init IIFE but never populated or referenced anywhere —
  only `allEntityDatalist` is used (review.js:361, 396, 539; actions.js:533).
  Pure dead code → remove the creation loop.
- `loadEntities()` runs once at init (main.js:420). After a `new_entity`
  proposal is approved (the only path that creates Kanka entities — nothing
  auto-publishes), autocomplete can't offer the new entity as a relation target;
  typed names fall through to `entityId = null` (actions.js:531-538).
- Refresh triggers (full audit set, confirmed): after `_finalizeSync`
  (sync-stream.js:319), after `_finalizeRetry` (sync-stream.js:506), after a
  single `new_entity` approve (`approveAll`, actions.js:96 — `data.proposal`
  available in `.then`), and after a batch approve that applied ≥1 `new_entity`
  (`_batchApproveJournal` targets carry `type`).
- Import direction is acyclic: datalists.js imports only api.js + state.js, so
  actions.js (already imports `loadKnownTypes`) and sync-stream.js can import
  `loadEntities` directly.
- Cost caveat: `/api/entities` does 4× paginated throttled Kanka fetches
  (audit M21, still open — item 16). After-sync bursts don't compete with an
  active sync; the approve bursts are rare/user-driven.

### Dead CSS (style.css) → REMOVE
- `.relation-card .rel-accept-row` (:360-364) — no usage in JS/HTML → remove.
- `.relation-editor` + select/input (:511-516, incl. its section comment) —
  class never applied (relation form uses `.add-relation-form`) → remove.
- `.entity-name-editor` / `.type-selector` (:833-841, incl. comment) — never
  applied; the `editingField: 'name'` mode is vestigial → remove CSS; update the
  `state.js:23` comment to reflect synopsis-only. Defensive `=== 'synopsis'`
  branches (actions.js:483, review.js:282) stay as harmless one-line fallbacks.
- `.edit-mode-banner` / `.visible` (:500-508) and `#syncIndicator .loading-spinner`
  (:619) — **KEEP** (M16/M17 are wire decisions).
- Reverse gap: diff.js:130, 145 apply class `diff-keep` with no CSS rule → add a
  comment next to the `.diff-add`/`.diff-del` rules (style.css:230-231) noting
  `.diff-keep` is intentionally unstyled (default text for unchanged lines).

## Approach

- **M16:** small `updateEditBanner()` helper in actions.js toggling `.visible`
  from `state.editingField`; called at the end of `startEdit`, on `saveEdit`'s
  success path, and in `cancelEdit`. No markup/CSS changes (banner text already
  accurate once shown).
- **M17:** `updateSyncIndicator` added to the existing 5 s timer in main.js;
  new exported `reattachIfSyncRunning()` in **sync.js** (it owns
  `startElapsedTimer`; sync-stream.js stays acyclic from sync.js) that queries
  `/api/sync/status`, adopts a running job (`started_at * 1000`), calls
  `connectSyncStream` + `startElapsedTimer` + `updateSyncIndicator`; called
  fire-and-forget from `initApp`.
- **M22:** delete per-type datalist loop; `loadEntities()` at the four trigger
  points above.
- **Dead CSS:** remove the three dead blocks; diff-keep comment; state.js
  comment fix.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/actions.js` — `updateEditBanner` helper + 3 call sites; `loadEntities` import + approve/batch refresh hooks
- `kanka_wiki_updater/review/web/static/js/main.js` — import `updateSyncIndicator` + `reattachIfSyncRunning`; combined 5 s interval; initApp reattach call
- `kanka_wiki_updater/review/web/static/js/sync.js` — new exported `reattachIfSyncRunning()`; `updateSyncIndicator` import
- `kanka_wiki_updater/review/web/static/js/sync-stream.js` — `loadEntities` import + calls in `_finalizeSync`/`_finalizeRetry`
- `kanka_wiki_updater/review/web/static/js/datalists.js` — remove per-type datalist creation loop
- `kanka_wiki_updater/review/web/static/css/style.css` — remove 3 dead blocks; diff-keep comment
- `kanka_wiki_updater/review/web/static/js/state.js` — `editingField` comment only
- Unchanged: index.html (banner + indicator markup stay), ui.js (function stays), routes (no server changes needed)

## Reuse

- `connectSyncStream` (sync-stream.js:52) — close-before-open reattach.
- `updateSyncIndicator` (ui.js:129) — exists, just needs callers.
- `loadEntities` / `populateEntityDatalists` (datalists.js:74, 62) — refresh path.
- `startElapsedTimer` (sync.js) — reattach elapsed display.
- `beginApply`/identity-revalidation patterns already in approveAll/batch paths
  — the new_entity refresh hooks slot into those existing success paths.

## Steps

- [x] Step 1 — M16: `updateEditBanner()` in actions.js; call from `startEdit` (end), `saveEdit` (success path), `cancelEdit`
- [x] Step 2 — M17a: combined `setInterval` in main.js refreshing `updateStats` + `updateSyncIndicator`
- [x] Step 3 — M17b: `reattachIfSyncRunning()` in sync.js (status query → adopt running job → connectSyncStream + startElapsedTimer + indicator, `started_at*1000`); fire-and-forget call in `initApp`; document the retry-job caveat
- [x] Step 4 — M22: remove per-type datalist loop in datalists.js; `loadEntities()` in `approveAll` (new_entity), `_batchApproveJournal` (flag when a new_entity target applies OK), `_finalizeSync`, `_finalizeRetry`
- [x] Step 5 — dead CSS: remove `.rel-accept-row`, `.relation-editor` block, `.entity-name-editor`/`.type-selector` block; diff-keep comment near style.css:230; state.js:23 comment
- [x] Step 6 — verify: ruff, pytest, bun test; manual smoke below
  (banner flow + clean-load smoke done in browser; mid-sync reload and
  new-entity autocomplete smokes need a live Kanka run — user-side)

## Verification

- `ruff check .` (no Python changes expected — frontend-only; run for hygiene)
- `pytest tests/test_review/` — test_review_web.py fetches all JS modules
  (JS_MODULES tuple); no test asserts on removed surfaces (grep-verified), run
  to confirm module integrity.
- `bun test` — tests/js/helpers/dom-stubs.js stubs the DOM; datalists.js IIFE
  change must not break module import under the stubs.
- Manual smoke (web UI at 127.0.0.1:5555):
  - Press `e` (or click edit): banner appears; **Save** commits the edit (toast,
    banner hides); **Cancel** discards (with confirm when dirty).
  - Start a sync, reload the page mid-sync: amber indicator appears within ~5 s
    with entity count; opening the Sync tab shows the running job; completion
    fires the normal finalize path.
  - Approve a `new_entity` proposal, then open add-relation: the new entity is
    offered in the target autocomplete.
  - No console errors on load; per-type datalists gone from DOM (only
    `relationTypeDatalist` + `allEntityDatalist` remain).