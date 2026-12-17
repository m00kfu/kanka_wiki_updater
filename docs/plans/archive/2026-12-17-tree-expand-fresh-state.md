# Tree-expand fresh-state fix: `getCurrentExpanded` must return a live array

**Date:** 2026-12-17 · **Origin:** follow-up finding from audit item 7 manual verification. Not in `.docs/ui-audit-2026-12-17.md` (that doc stays untouched — gitignored scratch); distinct from audit item 8 (H5/M8 tree-state flush/merge), which remains a separate concern.

## Context

On a fresh DB (no saved `_tree_state` — first install, or after `cli reset` which drops all seven tables), the server's `/api/tree-state` returns `{per_tab: {}}` (`routes_meta.py:57-61`), so `state.treeState.per_tab` is `{}` and `per_tab[state.currentTab]` is `undefined`.

`getCurrentExpanded()` (`state.js:93-96`) then returns a **detached** `[]` instead of the tab's live expand array. Every write path pushes into that throwaway array and the write is lost. Four sites share this root cause:

1. `toggleJournalGroup` (`tree.js:25-34`) — the reported bug: first journal-header click on a fresh DB is a **no-op** (group never expands; `saveTreeState` persists `expanded: []`).
2. `loadProposals` auto-expand loop (`main.js:156-167`) — pending journal groups fail to auto-expand on first load, contradicting the code's own documented intent ("newly-synced proposals appear under an expanded journal").
3. `applyDefaultExpandState` (`state.js:136-150`) — same push-into-detached-array pattern (runs at the end of `loadProposals`, `main.js:211`).
4. `sync-stream.js:152-163` — SSE placeholder handler targets the `'new'` tab **regardless of the active tab**, so it can't use `getCurrentExpanded()`; it reads `per_tab.new` directly with a detached `[]` fallback. On a fresh DB the local push is lost (sidebar stays collapsed) while a divergent copy still gets POSTed to the server → local/server divergence until reload.

The bug self-heals only once something creates the entry: `switchTab` (`main.js:50-53`) or `selectProposal` (`actions.js:78-81`) — but on the initial `'new'` tab neither is reachable without first expanding a group (chicken-and-egg). Existing databases are mostly unaffected (tree state persists across sessions), so this bites fresh installs and post-`reset` runs.

## Approach

Single new helper in `state.js` — `ensureTabState(tab)` — that creates (and array-normalizes) the per-tab entry and returns the **live** object. `getCurrentExpanded()` delegates to it; `sync-stream.js` reuses it for its `'new'`-tab read. No caller changes shape otherwise; all write paths start working unchanged.

```js
// state.js
export function ensureTabState(tab) {
  var pt = state.treeState.per_tab[tab];
  if (!pt) {
    pt = state.treeState.per_tab[tab] = { expanded: [], selected_id: null };
  }
  if (!Array.isArray(pt.expanded)) pt.expanded = [];
  return pt;
}

export function getCurrentExpanded() {
  return ensureTabState(state.currentTab).expanded;
}
```

```js
// sync-stream.js (replaces the detached ternary at :152-156)
var newExpanded = ensureTabState('new').expanded;
```

Read-only callers (`renderSidebar` `tree.js:94`, `saveTreeState` `tree.js:20`) are unaffected semantically — entry creation is a harmless consistency side effect, and the next debounced save persists a well-formed entry.

Deliberately **not** changed (minimal diff; all now redundant-but-harmless ensures or guarded reads):
- `getCurrentSelectedId()` (`state.js:98-101`) — read-only; `null` is correct semantics, and after `ensureTabState` runs it finds the entry.
- `switchTab` ensure (`main.js:50-53`), `selectProposal` ensure (`actions.js:78-81`), visibility-check guard (`main.js:205-206`).
- Server merge logic (`routes_meta.py:66-87`) — already correct.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/state.js` — add `ensureTabState`; `getCurrentExpanded` delegates
- `kanka_wiki_updater/review/web/static/js/sync-stream.js` — placeholder auto-expand uses `ensureTabState('new')` (+ import)
- `tests/js/state.test.js` — new `ensureTabState` / `getCurrentExpanded` describe blocks
- `tests/test_review/test_review_web.py` — small source-assertion class (bun can't import sync-stream.js: EventSource/DOM)

No runtime Python changes.

## Reuse

- `tests/js/state.test.js` existing style: bun, imports `state` from state.js, `afterEach` reset pattern (extend it to reset `state.treeState = { per_tab: {} }`).
- `TestInflightGuardSources._get_js` source-reading pattern in `tests/test_review/test_review_web.py` for the sync-stream assertion.
- Item-7 manual harness pattern: fresh temp `DATA_DIR`, dummy `KANKA_TOKEN`/`KANKA_CAMPAIGN_ID`, review web on a spare port (page load + tree-state routes never call Kanka, so no API mock needed as long as apply/sync aren't clicked).

## Steps

- [x] 1. `state.js`: add `ensureTabState(tab)` (code above); `getCurrentExpanded()` delegates; comment states the live-array contract.
- [x] 2. `sync-stream.js`: replace the `per_tab.new && Array.isArray(...) ? ... : []` ternary with `ensureTabState('new').expanded`; add `ensureTabState` to the state.js import.
- [x] 3. `tests/js/state.test.js`: `ensureTabState` — (a) missing tab → creates `{expanded: [], selected_id: null}`, same reference on second call; (b) non-array `expanded` → normalized to `[]`; (c) tabs independent (`'reviewed'` created without touching `'new'`). `getCurrentExpanded` — (d) follows `state.currentTab`; (e) push persists across calls (the regression: detached array); (f) existing entry preserved. Reset `treeState` in `afterEach`.
- [x] 4. `tests/test_review/test_review_web.py`: `TestTreeStateSources` — assert state.js `getCurrentExpanded` delegates to `ensureTabState`, and sync-stream.js imports `ensureTabState` and no longer contains the detached `state.treeState.per_tab.new && Array.isArray` fallback.
- [x] 5. `ruff check .` + `ruff format .` + `pytest` + `bun test` (full-suite regression; Python unchanged).
- [ ] 6. Manual pass (fresh DB, Playwright): seed temp `DATA_DIR` with synthetic pending proposals via `queue_manager`, run review web on a spare port:
  (a) first load auto-expands pending journal groups (was: collapsed);
  (b) collapse a group → click header → **expands** (the original no-op bug);
  (c) click a proposal → detail pane renders (selection intact);
  (d) reload → expand + selection persist (save landed; `per_tab.new` exists server-side);
  (e) regression: with pre-existing tree state (seeded `expanded`/`selected_id`), behavior identical.
  SSE placeholder path (site 4) is covered by the step-4 source assertion + code review — triggering it manually requires a live sync job.

## Verification

- `bun test` — new tests green (esp. (e): push-persists, which fails on the old detached array).
- `pytest` — full suite green (baseline: 983 passed / 10 skipped; +2 source tests).
- Manual (a)–(e) on a real browser; zero console errors.
- `git diff` limited to the four files above.