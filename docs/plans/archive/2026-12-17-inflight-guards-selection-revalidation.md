# In-flight guards on apply paths + selection re-validation — 2026-12-17

## Context

Item 7 (first structural item) of the fix order in `.docs/ui-audit-2026-12-17.md`:
**in-flight guards on all apply paths + selection re-validation after every await
(H2, H4, M5) — back-port the `batchApproveJournal` pattern.** Quick wins 1–6 shipped
in `cf21c31`. Root theme being addressed: the keyboard bypasses every guard the mouse
path gets (loading overlay blocks pointer, not keys), and "await, then write shared
state" sites never re-validate identity — in a tool where approval writes to the live
Kanka wiki, both classes produce wrong data on Kanka.

`batchApproveJournal` (`actions.js:134+`) is the reference pattern: in-flight flag
(`_batchApproving`, actions.js:14), active-sync refusal, per-iteration re-resolution
by stable `proposal_id`, re-check that the proposal is still pending before applying,
partial-failure reporting.

## Findings (verified against current source)

### H2 — no in-flight guard on the apply paths

- `approveAll` (`actions.js:87-130`), `approveSynopsisOnly` (`actions.js:~255-297`),
  `rejectCurrent` (`actions.js:~299-326`), `regenerateProposal` (`actions.js:~482-515`)
  have no re-entry guard. The overlay (`style.css:595+`, `position:fixed; inset:0`)
  blocks clicks but not keyboard: `a`/`s`/`r`/`g` re-fire while the first request is in
  flight (Kanka applies take seconds at ~2.1 s/request pacing).
- Backend `update_status` (`routes_review.py:49-104`) never re-checks
  `proposal['status']` before `sync_engine.apply_proposal` — two concurrent requests
  both see `pending` and apply twice → **duplicate entity creation / duplicate
  relations on Kanka** for `new_entity` proposals.
- `batchApproveJournal` already guards re-entry but does not share its flag with the
  single-action paths, and the single paths don't respect it either.

### H4 — post-`await` writes to `proposals[...]` don't re-validate the selection

Keyboard `n`/`p` (`main.js:309, 319`) keep moving `state.selectedIndex` during slow
awaits; a `loadProposals()` refresh can replace array contents mid-flight. Every write
site below lands on whatever index/selection is current at landing time, not the one
at call time — a slow regenerate of A can overwrite B after two `n` presses:

| Site | Write | Await before it |
|---|---|---|
| `actions.js:47` | `proposals[i] = result[j]` (selectProposal placeholder branch) | `/api/proposals` fetch |
| `actions.js:101` | `proposals[state.selectedIndex] = data.proposal` (approveAll) | status POST + queue refresh |
| `actions.js:269` | same (approveSynopsisOnly) | status POST |
| `actions.js:312` | same (rejectCurrent) | status POST |
| `actions.js:375` | same (saveEdit) | `/edit` POST |
| `actions.js:444` | same (addRelation) | type-register + relation POST |
| `actions.js:470` | same (deleteRelation) | relation POST |
| `actions.js:506` | same (regenerateProposal) | **LLM regenerate (seconds–minutes; worst case)** |
| `review.js:85` | `proposals[selIdx] = result[ri]` (renderContent placeholder resolver) | `/api/proposals` fetch |
| `review.js:520` | `proposals[state.selectedIndex] = result.proposal` (saveRelationEdit) | type-register + relation POST |

### M5 — placeholder resolution (review.js:56-100)

- `selIdx` captured before fetch; `hooks.loadProposals()` mid-flight can replace array
  contents → write lands on the wrong entry (same class as H4).
- Every `renderContent()` while a placeholder is selected re-fires `/api/proposals`
  (no dedup) — during sync, `proposal_pushed` events re-render per event.
- On a miss the `.then` falls through: nothing rendered, pane keeps stale content, no
  "still resolving" hint; `.catch` only hides the overlay. `apiCall` already toasts
  network errors.
- `selectProposal`'s placeholder branch (`actions.js:16-64`) duplicates the resolver
  logic with the same stale-index issue (no dedup there is click-driven; lower risk).

## Approach

Back-port the `batchApproveJournal` pattern in three pieces:

### A. Shared in-flight guard (H2)

Add to `state.js` (the shared-state module — the guard must be visible to actions.js,
review.js, and main.js without import cycles):

```js
// state object
applyInFlight: false,

export function beginApply() {
  if (state.applyInFlight) return false;
  state.applyInFlight = true;
  return true;
}
export function endApply() {
  state.applyInFlight = false;
}
```

- Guarded paths (the slow, state-mutating ones — **decision: slow paths only**):
  `approveAll`, `approveSynopsisOnly`, `rejectCurrent`, `regenerateProposal` — each:
  `if (!beginApply()) return;` at entry, `endApply()` in a `finally` covering the whole
  async body. Re-entry is a silent return (matches the `_batchApproving`
  convention); the overlay already signals activity. Queue-only mutations
  (saveEdit, relation add/delete/edit) stay unflagged — identity re-validation only;
  residual double-click duplicate-relation risk is M11 territory, noted not fixed here.
- `batchApproveJournal` migrates from its private `_batchApproving` var to the shared
  flag (`beginApply`/`endApply` around the full body incl. the pre-check fetches and
  `confirm()`), so batch and single paths mutually exclude.
- Ordering note: `approveAll`/`approveSynopsisOnly`/`rejectCurrent` call
  `await saveEdit()` internally when editing — `saveEdit` stays **unguarded** (fast,
  idempotent, queue-only), so no self-deadlock.
- Keyboard/button double-presses become no-ops via the flag (covers M11's duplicate
  POST concern; visual button-disable polish stays out of scope).

### B. Selection identity re-validation (H4)

Add a pure helper to `state.js` (bun-testable):

```js
export function findProposalIndex(proposalId) {
  for (var i = 0; i < proposals.length; i++) {
    if (proposals[i] && proposals[i].proposal_id === proposalId) return i;
  }
  return -1;
}
```

Rule for every post-await write: capture the identity **before** the await
(`pid = currentProposalId()`, already done at every site; or the placeholder object
reference), and on landing **write + re-render only if the identity still holds and
still matches the current selection** — otherwise skip the write entirely (the server
queue is the source of truth; the next `loadProposals()` refresh reconciles, and the
view keeps the user's current selection instead of being yanked back):

```js
var idx = findProposalIndex(pid);
if (idx !== -1 && idx === state.selectedIndex) {
  proposals[idx] = result.proposal;
  renderSidebar();
  renderContent();
  ...
}
```

- For the three status-POST paths (approveAll/approveSynopsisOnly/rejectCurrent) the
  full-queue refresh + `_advance(oldIndex)` afterwards stays as-is; only the
  intermediate `proposals[state.selectedIndex] = data.proposal` write gains the
  identity check (it matters only when the refresh fails).
- For the two placeholder sites the identity is the **object reference**, not the id
  (placeholders are synthetic, no `proposal_id`): capture `var ph = proposals[selIdx]`
  before the fetch; on landing `var idx = proposals.indexOf(ph)` — `-1` means
  `loadProposals()` already replaced/removed it → skip. This subsumes the
  `_sync_placeholder === true` re-check M5 asks for.
- `addRelation`'s post-landing form-clear (`document.getElementById('newRelTarget')...`)
  gets null-guards — the pane may have re-rendered mid-flight.

### C. Placeholder resolver hardening (M5, review.js)

- **Identity check** per B (object reference + indexOf).
- **Dedup**: module-level `_resolving` flag in review.js — while a resolution fetch is
  in flight, later `renderContent()` calls skip the fetch (and skip re-showing the
  overlay); the in-flight fetch renders on landing.
- **Miss card**: on a miss (or `apiCall` null/error), `hideLoading()` and render a
  "Resolving proposal…" card (reuse `.empty-state` class, `style.css:481`) with the
  entity name and a "waiting for sync to finish" hint, instead of leaving a stale pane.

### D. Backend idempotency re-check (H2 defense in depth) — **approved (user, 2026-12-17)**

In `update_status` (`routes_review.py:49+`), re-load the queue and re-check
`proposal.get('status') == 'pending'` **inside `_sync_lock`**, immediately before
`apply_proposal`; on mismatch return 409 `{'error': 'Proposal already applied or
rejected'}` (`apiCall` surfaces `error` in a toast). This closes the double-apply hole
for any client (two tabs, batch + single racing), not just this UI. Partial-failure
applies keep status `pending`, so retries still pass.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/state.js` — `applyInFlight` +
  `beginApply`/`endApply` + `findProposalIndex`
- `kanka_wiki_updater/review/web/static/js/actions.js` — guards on the 4 paths;
  identity re-validation at 8 write sites; `_batchApproving` → shared flag
- `kanka_wiki_updater/review/web/static/js/review.js` — placeholder resolver
  (identity, dedup, miss card); `saveRelationEdit` identity re-validation
- `kanka_wiki_updater/review/web/routes_review.py` — idempotency re-check (D)
- `tests/js/state.test.js` — `findProposalIndex` unit tests
- `tests/test_review/test_review_web.py` — frontend-source assertions for the guard
  pattern (established `_get_js` concat style) + double-approve 409 test

## Reuse

- `currentProposalId()` (`state.js:107`) — already captures the stable id at every
  site; keep using it as the identity source.
- `hooks.loadProposals()` (`state.js`) — refresh path after writes; unchanged.
- `.empty-state` CSS (`style.css:481`) for the M5 miss card.
- `apiCall` (`api.js`) already toasts non-ok bodies incl. `error` field → the D 409
  needs no frontend handling beyond the existing `if (!data) return`.
- Test patterns: `tests/js/state.test.js` (bun, imports state.js directly);
  `TestNewlineEscaping._get_js` content-assertion style in test_review_web.py.

## Steps

- [x] 1. state.js: add `applyInFlight`, `beginApply`/`endApply`, `findProposalIndex`
- [x] 2. actions.js: guard the 4 slow paths; migrate `batchApproveJournal` to the
      shared flag (try/finally incl. confirm-cancel path)
- [x] 3. actions.js: identity re-validation at the 8 write sites (+ form-clear
      null-guards in addRelation)
- [x] 4. review.js: placeholder resolver identity + `_resolving` dedup + miss card;
      `saveRelationEdit` identity re-validation
- [x] 5. routes_review.py: pending-status re-check inside `_sync_lock` (D)
- [x] 6. Tests: bun `findProposalIndex`; pytest source assertions + double-approve 409 test
- [x] 7. `ruff check .` + `ruff format .` + `pytest` + `bun test`; manual pass:
      double-tap `a` during a slow approve, `g`-regenerate then navigate away,
      placeholder selected during sync

## Verification

- `bun test` — new state.js helper tests green.
- `pytest tests/test_review/ -v` (+ full suite) — incl. new 409 test if D approved;
  existing `TestStatusWithSync` single-POST flows unaffected.
- `ruff check . && ruff format --check .`
- Manual (web UI at 127.0.0.1:5555):
  - Hold an approve in flight (Kanka throttling makes it observable), press `a`/`s`/`r`
    repeatedly → single apply, no duplicate toast/queue churn.
  - Start `g` regenerate on proposal A, press `n` twice, let it land → pane stays on
    B, A's result not visible on B (server queue confirms A updated).
  - Select a sync placeholder, fire several `proposal_pushed` events → one resolution
    fetch; if the sync hasn't produced data yet → "Resolving proposal…" card, not a
    stale pane.
  - Two browser tabs approving the same proposal → second gets an "already applied"
    toast (409).