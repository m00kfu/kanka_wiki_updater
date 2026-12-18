# UI Audit Follow-ups 17–21 — 2026-12-17

## Context

Items 17–21 from the "Remaining items" section of `.docs/ui-audit-2026-12-17.md`
(follow-ups on just-completed work, added after items 1–16 shipped). Each claim was
re-verified against current source; line numbers below are current, not audit-time.
Goal: ship the five small frontend fixes in one pass.

## Verified findings & approach

### 17. Action-bar button in-flight disable (M11) — VALID

`main.js` `wireStaticHandlers()` wires the static buttons with plain listeners;
there is no visual disable while a slow apply POST runs. Item 7 (H2/H4) shipped the
`beginApply`/`endApply` state guard (`state.js:147-155`) which covers keyboard, but
the mouse path gets no in-flight feedback.

**Fix:** in `wireStaticHandlers`, wrap the async action handlers in an in-flight
wrapper: disable the button on click, re-enable when the handler promise settles
(`finally`). Scope: the five async-wired buttons — `saveEditBtn`, `approveBtn`,
`approveSynopsisBtn`, `regenerateBtn`, `rejectBtn`. Leave `cancelEditBtn` and
`shortcutToggle` as plain listeners (synchronous local UI — no request to guard).

```js
function wireInFlight(id, fn) {
  var el = document.getElementById(id);
  if (!el) return;
  el.addEventListener('click', function () {
    el.disabled = true;
    Promise.resolve(fn()).finally(function () {
      el.disabled = false;
    });
  });
}
```

Notes:
- Early-return paths (e.g. confirm declined in `rejectCurrent`, `beginApply()` losing
  the race) settle the promise immediately → button re-enables within a microtask.
- `.btn:disabled` styling already exists (`style.css:499`, M23 pass) — no CSS work.
- All five handlers are `async` → always return promises; `Promise.resolve(fn())`
  also covers a synchronous throw-inside-async (becomes a rejected promise — add a
  no-op `.catch`? `fn()` rejections are currently unhandled in some paths; keep the
  wrapper faithful: re-enable in `finally`, let rejections propagate as today).

**Test:** source assertion in `tests/test_review/test_review_web.py`
(`TestInflightGuardSources`-style): `wireInFlight` present in main.js, plain wiring
gone for the five ids. Manual: double-click Approve during a slow apply.

### 18. `rejectCurrent` toast styling — ALREADY DONE (styling); undo = open question

The audit-time claim (`actions.js:323`, red `error` toast) is stale: the M12 fix
(item 11, commit 8343ef2) already switched it to `showToast('Rejected', 'warning')`
(current `actions.js:409`) with a comment citing the audit. **Remaining piece: the
"consider an undo affordance" suggestion.** Undo would need:
- backend: `REVIEW_STATUSES` (`sync_events.py:153`) only accepts the three terminal
  statuses — reverting to `pending` needs a new route or status;
- frontend: `#toast` is a text-only div (`ui.js:34-43`) — an action button needs a
  new toast-with-action component.

**Decision (user, 2026-12-17): close as done** — styling shipped with item 11;
no undo work in this pass. Note the undo idea as a future candidate (backend route
+ toast-with-action component) when the audit doc is next updated.

### 19. Placeholder journal fix corrects only the first match — VALID (refined fix)

`sync-stream.js` `entity_progress` handler (~line 84-92):

```js
for (var pi = 0; pi < proposals.length; pi++) {
  if (!proposals[pi]._sync_placeholder) continue;
  if (proposals[pi].entity_name !== data.name) continue;
  if (proposals[pi].source_journal === data.journal_name) break; // already correct
  proposals[pi].source_journal = data.journal_name;
  break;
}
```

Two defects beyond the reported one:
1. **Early `break`** — only the first name-matching placeholder is ever corrected;
   an entity in two journals (two placeholders, e.g. one resolved `Journal A`, one
   still `Syncing...`) leaves the second stale. (The reported bug.)
2. **Clobbering** — removing the `break` naively makes the loop overwrite a
   *resolved* placeholder: event for journal B matches placeholder A first, sets it
   to B, destroying the correct A assignment.

**Fix:** scan all name-matching placeholders; only correct the unresolved ones
(`source_journal === 'Syncing...'`); never touch resolved placeholders; no clobber:

```js
for (var pi = 0; pi < proposals.length; pi++) {
  if (!proposals[pi]._sync_placeholder) continue;
  if (proposals[pi].entity_name !== data.name) continue;
  if (proposals[pi].source_journal !== 'Syncing...') continue; // resolved — leave alone
  proposals[pi].source_journal = data.journal_name;
}
```

(`proposal_pushed` dedups by name+journal, so at most one `Syncing...` placeholder
exists per name in practice; the loop is defensive regardless.)

**Test:** extract the loop into an exported helper (e.g.
`_patchPlaceholderJournals(name, journalName)` in sync-stream.js, operating on the
imported `proposals` array) and add a `tests/js/` bun test (pattern:
`tests/js/state.test.js` imports real modules; sync-stream.js imports are DOM-safe
under `tests/js/helpers/dom-stubs.js`). Plus manual check during a live sync with a
cross-journal entity.

### 20. "Best-effort" cancel still pops an error toast — VALID

`sync.js:696`: `apiCall('/api/sync/cancel?...', 'POST').catch(function () {})` —
`apiCall` catches internally and toasts every failure (`api.js:26-28`), so the
`.catch` is dead code and a failed cancel shows a red error toast despite the
optimistic `cancelled` state set two lines later.

**Decision (user, 2026-12-17): `silent` option on `apiCall`.** 4th param `opts`
with `opts.silent` skipping the toast; cancel call passes `{ silent: true }`, dead
`.catch` removed. Reusable — the same dead-catch pattern exists at
`sync-stream.js:200` (tree-state POST; out of scope for this pass, noted).

```js
export async function apiCall(url, method, body, opts) {
  ...
  } catch (e) {
    if (!(opts && opts.silent)) showToast('Error: ' + e.message, 'error');
    return null;
  }
}
```

All existing call sites pass ≤3 args → unaffected. Source assertion: cancel call
uses `{ silent: true }`; no `.catch` chained on it.

### 21. Dead `pos !== null` checks in n/p shortcuts — VALID

`main.js` keyboard handler (~lines 312, 322): `visible.indexOf(state.selectedIndex)`
returns `-1` when nothing is selected (or the selection isn't visible), never
`null`. Current de-facto behavior: `n` jumps to the first visible proposal
(`-1 < length - 1` is true), `p` does nothing (`-1 > 0` is false) — asymmetric.

**Decision (user, 2026-12-17): mail-client style (Gmail j/k precedent).**
Nothing selected → `n` selects the first visible proposal, `p` selects the last.

Implementation: compute `pos = visible.indexOf(state.selectedIndex)`; when
`pos === -1` (nothing selected, or selection not visible in this tab): `n` →
`visible[0]`, `p` → `visible[visible.length - 1]`. Otherwise keep the existing
forward/backward step. Replace the dead `!== null` comparisons with explicit `-1`
handling so the intent is readable. Edge: `visible.length === 0` → no-op.

**Test:** source assertion (main.js contains the `-1` handling, no `pos !== null`)
or manual keyboard check; the handler is DOM-coupled (no bun harness for main.js).

## Files to modify

- `kanka_wiki_updater/review/web/static/js/main.js` — items 17, 21
- `kanka_wiki_updater/review/web/static/js/sync-stream.js` — item 19 (helper extraction)
- `kanka_wiki_updater/review/web/static/js/sync.js` — item 20 (cancel call)
- `kanka_wiki_updater/review/web/static/js/api.js` — item 20 (if option (a) chosen)
- `tests/js/` — new test file for item 19 helper (if extracted)
- `tests/test_review/test_review_web.py` — source assertions for items 17, 21 (and 19 if not bun-tested)

## Reuse

- `beginApply`/`endApply` (`state.js:147-155`) — already guards the apply paths;
  item 17 adds only the visual disable layer.
- `.btn:disabled` CSS (`style.css:499`) — exists from the M23 pass.
- `tests/js/helpers/dom-stubs.js` — bun DOM stubs for module-import tests.
- `TestInflightGuardSources` pattern (`tests/test_review/test_review_web.py`) —
  JS-source assertions via the Flask test client.

## Steps

- [x] Item 17: `wireInFlight` wrapper for the five async-wired buttons in `wireStaticHandlers`
- [x] Item 19: extract + fix the placeholder journal loop (skip resolved, no clobber, scan all)
- [x] Item 20: `silent` option on `apiCall`; cancel call uses `{ silent: true }`, dead `.catch` removed
- [x] Item 21: symmetric n/p — `pos === -1` → n selects first visible, p selects last; empty list → no-op
- [x] Item 18: closed as done (styling shipped with item 11; undo noted as future candidate)
- [x] Tests: bun test for item 19 helper; source assertions for 17/21
- [x] `ruff check .` + `ruff format .` (if any .py touched) + `pytest` + `bun test`
- [x] Manual verification pass (17 + 21 verified live in browser; 19/20 test-covered per user decision 2026-12-18)
- [ ] GitNexus: `node .gitnexus/run.cjs analyze` after commit (AGENTS.md convention)

## Verification

- `bun test` — new item-19 helper tests + existing suite green.
- `pytest tests/test_review/test_review_web.py` — source assertions green.
- Manual (web UI at http://127.0.0.1:5555):
  - 17: click Approve during a slow apply → button visibly disabled until settle.
  - 19: run a sync where one entity appears in two journals → both placeholders
    resolve to their real journals (no stale `Syncing...`, no clobber).
  - 20: cancel a running sync → no red toast on failure (silent); UI shows cancelled.
  - 21: with nothing selected, `n` selects the first visible proposal, `p` the last.