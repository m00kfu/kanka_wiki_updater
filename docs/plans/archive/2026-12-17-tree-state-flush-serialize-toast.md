# Tree-state flush/merge before refetch (H5, M8) · serialize loadProposals (M1) · toast queue-fetch failures (M9)

Audit items from `.docs/ui-audit-2026-12-17.md` (frontend review-web UI audit).

## Context

During a sync, every `proposal_pushed` SSE event calls `hooks.loadProposals()`
(`sync-stream.js:314, 352, 470, 550`), which refetches `/api/proposals` +
`/api/tree-state` and re-renders. Three interacting defects plus two smaller ones:

- **H5 — `loadProposals` clobbers local tree state and cancels pending saves**
  (`main.js:61-62, 72-78`; `tree.js:12-26`):
  1. The `/api/tree-state` response **replaces** in-memory `treeState`
     (`state.treeState = results[1] || { per_tab: {} }`), discarding unsaved local
     expand/selection changes.
  2. The `treeStateVersion` bump (`main.js:62`) makes a pending debounced save
     skip itself (`tree.js:15-19`) — the change is lost in memory *and* on the
     server.
  3. The trigger is frequent during sync (per `proposal_pushed` event), so a
     background sync silently reverts the user's last selection/expand if it
     happened within the ~500 ms debounce + fetch window.
  4. The tree-state fetch's catch returns `{ per_tab: {} }` (`main.js:72-74`), so
     one transient failure wipes all expanded state.
- **M8 — `saveTreeState` debounce captures tab/state at fire time, not schedule
  time** (`tree.js:12-26`; `main.js:43-44`): toggling a group and switching tabs
  within 500 ms posts the **destination** tab's state (overwriting its server
  entry) and never persists the originating tab's change.
- **M1 — `loadProposals` has no in-flight guard** (`main.js:61-221`): each
  `proposal_pushed` starts a fresh `Promise.all`; nothing serializes or epochs
  responses. An older response arriving last overwrites newer data; an event
  burst produces N full re-renders.
- **M9 — queue-fetch failures are silently swallowed** (`main.js:217-219`):
  `.catch(function () { /* silently ignore */ })` — the user keeps seeing stale
  data with no toast. Everything else surfaces errors via `showToast`.

## Approach

### 1. `tree.js` — schedule-time capture, flush, merge (fixes M8 + H5 persistence half)

Replace the version-guard debounce with a pending-save snapshot + flush API:

```js
var saveTreeTimeout = null;
var pendingSave = null; // { tab, expanded, selected_id } captured at schedule time

function postTreeState(save) {
  return apiCall('/api/tree-state', 'POST', {
    per_tab: { [save.tab]: { expanded: save.expanded, selected_id: save.selected_id } },
  });
}

export function saveTreeState() {
  if (saveTreeTimeout) clearTimeout(saveTreeTimeout);
  // Capture at schedule time (M8): the tab may switch (or a refetch may
  // replace treeState) between schedule and fire — the POST must carry the
  // state that was current when the change happened. `expanded` is the live
  // per-tab array (ensureTabState), so later mutations before fire are kept.
  pendingSave = {
    tab: state.currentTab,
    expanded: getCurrentExpanded(),
    selected_id: getCurrentSelectedId(),
  };
  saveTreeTimeout = setTimeout(function () {
    saveTreeTimeout = null;
    var save = pendingSave;
    pendingSave = null;
    if (save) postTreeState(save);
  }, 500);
}

// Persist any pending debounced save immediately. loadProposals awaits this
// before refetching so the write lands server-side before the GET snapshot
// (H5): without the flush the refetch both cancels the pending save and
// replaces in-memory state with the stale server copy.
export function flushTreeState() {
  if (saveTreeTimeout) {
    clearTimeout(saveTreeTimeout);
    saveTreeTimeout = null;
  }
  var save = pendingSave;
  if (!save) return Promise.resolve();
  pendingSave = null;
  return postTreeState(save).then(function () {}, function () {}); // never rejects
}

// Merge a /api/tree-state response into state.treeState instead of replacing
// (H5). Tabs absent from the response keep their local entry. A save
// scheduled while the fetch was in flight is NEWER than the server snapshot:
// keep the captured local entry for that tab (its pending POST persists it).
// A null/invalid response (fetch failed) is a no-op — keep prior state rather
// than wiping expanded state (fixes the `{ per_tab: {} }` fallback wipe).
export function applyServerTreeState(serverState) {
  if (!serverState || !serverState.per_tab) return;
  var perTab = state.treeState.per_tab;
  for (var tab in serverState.per_tab) {
    perTab[tab] = serverState.per_tab[tab];
  }
  if (pendingSave) {
    perTab[pendingSave.tab] = { expanded: pendingSave.expanded, selected_id: pendingSave.selected_id };
  }
}
```

**Retire the `treeStateVersion` mechanism.** With flush-before-refetch, a save
scheduled before the refetch is always persisted first (never stale); a save
scheduled *during* the fetch window is newer than the GET snapshot and must be
allowed to POST — the version skip would suppress exactly that save and reopen
the H5 loss. So:

- `tree.js`: version check deleted (shown above).
- `state.js`: remove `treeStateVersion` field + comment.
- `main.js`: remove `state.treeStateVersion++` (line 62).
- `tests/test_sync/test_journal_identity.py::TestFrontendSelectionRestore`: the
  two source assertions (`test_js_saveTreeState_has_version_guard`,
  `test_js_loadProposals_bumps_version`) are rewritten to assert the new
  mechanism (see Steps).

Server side needs no change: `routes_meta.py::update_tree_state` already merges
per-tab partial updates (`routes_meta.py:64-83`), so flush/merge/debounce POSTs
compose safely.

### 2. `state.js` — coalescing guard for `loadProposals` (M1)

Mirror the existing `beginApply`/`endApply` pattern (`state.js:37-45`):

```js
// state object additions:
proposalsLoadInFlight: false,
proposalsReloadQueued: false,

// First caller wins; a call while in flight sets the trailing-reload flag and
// returns false (coalesce). endProposalsLoad() returns true when a trailing
// reload is owed.
export function beginProposalsLoad() {
  if (state.proposalsLoadInFlight) {
    state.proposalsReloadQueued = true;
    return false;
  }
  state.proposalsLoadInFlight = true;
  return true;
}

export function endProposalsLoad() {
  state.proposalsLoadInFlight = false;
  if (state.proposalsReloadQueued) {
    state.proposalsReloadQueued = false;
    return true;
  }
  return false;
}
```

Coalescing (one trailing refetch after the in-flight one lands) rather than
strict promise-chaining: an event burst (one `proposal_pushed` per proposal)
still costs at most 2 fetch+render cycles instead of N, and no data is lost —
the trailing reload always fetches the latest queue.

### 3. `main.js` — flush-first, coalesced, toasting `loadProposals`

```js
export function loadProposals() {
  if (!beginProposalsLoad()) return; // coalesce overlapping calls (M1)
  flushTreeState() // persist pending tree-state before the refetch (H5)
    .then(function () {
      return Promise.all([
        fetch('/api/proposals').then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        }),
        fetch('/api/tree-state')
          .then(function (r) { return r.json(); })
          .catch(function () { return null; }), // failure → keep local treeState
      ]);
    })
    .then(function (results) {
      applyServerTreeState(results[1]); // merge, not replace (H5)
      /* ... rest of the existing handler unchanged: resolvePlaceholderJournal,
         proposal matching, auto-expand, selection restore, visibility check,
         updateStats/renderSidebar/renderContent ... */
    })
    .catch(function (e) {
      // M9: surface queue-fetch failures instead of silently keeping stale data
      showToast('Could not refresh the proposal queue: ' + (e && e.message ? e.message : e), 'error');
    })
    .then(function () {
      if (endProposalsLoad()) loadProposals(); // trailing coalesced reload
    });
}
```

Changes vs today:

- `flushTreeState()` awaited **before** the fetches start (ordering: flush POST
  completes → GET snapshot sees it).
- `state.treeState = results[1] || { per_tab: {} }` → `applyServerTreeState(results[1])`.
- tree-state fetch failure returns `null` (handler keeps local state, no wipe);
  proposals fetch failure rejects → outer catch toasts (M9). Non-OK HTTP status
  on `/api/proposals` now throws instead of feeding a non-array into the match
  loops.
- `state.treeStateVersion++` removed.
- New imports: `flushTreeState`, `applyServerTreeState` from `./tree.js`;
  `beginProposalsLoad`, `endProposalsLoad` from `./state.js`; `showToast` from
  `./ui.js`.

`switchTab` keeps calling `saveTreeState()` (debounced) — with schedule-time
capture its "save current tab before switching" intent now actually works (M8).

### Out of scope (noted residual races)

- `sync-stream.js:160` placeholder auto-expand POSTs `/api/tree-state` directly
  (fire-and-forget, concurrent with a possible in-flight GET). The write
  persists server-side; only the in-memory mirror can lag until the next
  refresh. Routing it through the save queue is a separate improvement.
- A debounce timer that fires while a fetch is in flight can post pre-response
  state; the server merge makes this idempotent and the next change heals any
  divergence.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/review/web/static/js/tree.js` | schedule-time capture, `flushTreeState()`, `applyServerTreeState()`, drop version check |
| `kanka_wiki_updater/review/web/static/js/state.js` | drop `treeStateVersion`; add `proposalsLoadInFlight`/`proposalsReloadQueued` + `beginProposalsLoad`/`endProposalsLoad` |
| `kanka_wiki_updater/review/web/static/js/main.js` | flush-first coalesced `loadProposals`, merge tree state, toast on failure |
| `tests/test_sync/test_journal_identity.py` | rewrite `TestFrontendSelectionRestore` source assertions for the new mechanism |
| `tests/js/state.test.js` | pure-logic tests for `beginProposalsLoad`/`endProposalsLoad` |
| `tests/js/tree-state.test.js` (new) | capture-at-schedule (M8), `flushTreeState`, `applyServerTreeState` merge/keep-local, fetch-failure no-op — stub `globalThis.fetch` |

## Reuse

- `beginApply`/`endApply` (`state.js:37-45`) — guard pattern copied for the load coalescer.
- `apiCall` (`api.js`) — POST wrapper (already toasts hard errors; flush swallows its rejection).
- `showToast` (`ui.js:12-21`) — shared-timer toast for M9.
- `ensureTabState`/`getCurrentExpanded`/`getCurrentSelectedId` (`state.js`) — live-array accessors the capture uses.
- `routes_meta.py::update_tree_state` partial per-tab merge (`routes_meta.py:64-83`) — server already supports incremental POSTs; no backend change.
- `_read_js` helper (`tests/test_sync/test_journal_identity.py:29`) + the fetch-/static/js/*.js source-assertion style (`tests/test_review/test_review_web.py`).

## Steps

- [x] 1. `tree.js`: add `pendingSave` module var; rewrite `saveTreeState` to capture `{tab, expanded, selected_id}` at schedule time and POST the captured save on fire (no version check); add `flushTreeState()` and `applyServerTreeState()`.
- [x] 2. `state.js`: remove `treeStateVersion`; add `proposalsLoadInFlight`/`proposalsReloadQueued` fields and `beginProposalsLoad()`/`endProposalsLoad()`.
- [x] 3. `main.js`: rewrite `loadProposals` per §3 (coalesce guard, flush-first, `applyServerTreeState`, `r.ok` check on proposals fetch, tree-state failure → `null`, toast in outer catch); update imports; remove the version bump.
- [x] 4. Rewrite `TestFrontendSelectionRestore` in `tests/test_sync/test_journal_identity.py`: assert `saveTreeState` captures the tab at schedule time (captured `tab` used in the POST payload), `loadProposals` calls `flushTreeState()` before fetching tree-state, `applyServerTreeState` merge is used (no `state.treeState = results`), and the outer catch toasts.
- [x] 5. Add `tests/js/tree-state.test.js` (bun): stub `globalThis.fetch`; verify M8 capture (toggle on tab A → switch to tab B → timer fires → payload targets tab A with A's expanded), flush persists immediately and clears the timer, `applyServerTreeState` merges server tabs / keeps pending local entry / no-ops on `null`.
- [x] 6. Extend `tests/js/state.test.js`: `beginProposalsLoad` coalescing semantics (second call returns false + sets queued; `endProposalsLoad` returns true once, then false).
- [x] 7. `ruff format`/`ruff check` (test files), `bun test`, `pytest tests/test_sync/test_journal_identity.py tests/test_review/test_review_web.py`.

## Verification

- `bun test` — new tree-state + coalescer tests pass.
- `pytest tests/test_sync/test_journal_identity.py tests/test_review/test_review_web.py -v` — rewritten source assertions pass; existing tree-state/scroll/matching tests unaffected.
- `ruff check .` clean.
- Manual (`python -m kanka_wiki_updater.review.web`):
  1. Start a sync; during it, expand a journal group / select a proposal on the New tab → after `proposal_pushed` events land, the expand/selection must survive (H5).
  2. Toggle a group then immediately switch tabs (<500 ms), reload the page → the originating tab's toggle must be persisted (M8).
  3. With the server erroring on `/api/proposals` (e.g. stop/restart mid-request), the failure surfaces as an error toast instead of silent staleness (M9); a failing `/api/tree-state` alone keeps the local expand state.
  4. Rapid event burst → no out-of-order/stale queue rendering (M1); at most one trailing refetch after the in-flight one.