# Reject / delete-relation confirmations + error handling (UI audit item 11: M12, M13)

## Context

UI audit `.docs/ui-audit-2026-12-17.md` — suggested fix-order item 11
("Confirmations + error handling for reject/delete-relation (M12, M13)").
Items 1–10 have shipped (`cf21c31`, `844f19c`, `63fe514`, `0bf2896`, `4d18f97`).

Two destructive UI actions lack guardrails:

- **M12 — `rejectCurrent`** (`static/js/actions.js:299-326`): one keypress (`r`,
  `main.js:356-357`) rejects the viewed proposal with no `confirm()`, unlike
  revert/retry/batch-approve which all confirm. It calls an unconditional
  `hideLoading()` inside `.then` with **no matching `showLoading`** — a stray
  hide that can kill an unrelated visible overlay (e.g. selectProposal's
  "Resolving proposal..." overlay). No `.catch` on the `apiCall` chain →
  unhandled rejection if anything in the `.then` body throws. Success toast is
  `showToast('Rejected', 'error')` — error styling for a normal outcome
  (adjacent audit finding: "compounds M12").
- **M13 — `deleteRelation(idx)`** (`static/js/actions.js:456-475`): single
  click, no `confirm()`, no undo. `var rel = p.relation_changes[idx]` is read
  without bounds/null check: if `loadProposals()` replaced/shrank the proposal
  between render and click, `rel.target_name` throws a TypeError inside an
  async function with no handler → silent failure.

Server-side fact (verified): `rejected` ∉ `APPLY_REVIEW_STATUSES`
(`sync/sync_events.py:153-155`) → reject is a **fast local-only SQLite status
change**; no Kanka sync, no `_sync_lock`. `apiCall` (`api.js`) already toasts
failures and returns `null`, so both call sites handle `null` results; the
remaining gaps are the UX guards and unhandled rejections from non-apiCall code.

## Approach

### 1. `rejectCurrent` (actions.js)

Order of guards mirrors `regenerateProposal` (confirm → lock → work):

- [x] `confirm()` **before** `beginApply()` — declined confirm must not touch
      the apply lock. Text includes the entity name, e.g.
      `confirm('Reject the proposal for "' + p.entity_name + '"?')` (resolve
      `p` from `proposals[state.selectedIndex]` first).
- [x] **Decision (user): matching show/hide pair** — `showLoading('Rejecting
      proposal...')` after the auto-save step (same order as `approveAll`:
      beginApply → autoSave → showLoading → POST), `hideLoading()` in both
      `.then` and `.catch`.
- [x] `.catch(function () { hideLoading(); })` on the `apiCall(...).then(...)`
      chain — mirrors `approveAll`'s catch exactly.
- [x] **Decision (user): success toast `'error'` → `'warning'`** —
      `showToast('Rejected', 'warning')` (adjacent audit finding;
      "compounds M12"). Undo affordance stays out of scope.

### 2. `deleteRelation` (actions.js)

- [x] Guard `p`: `if (!p) { showToast('No proposal selected.', 'error'); return; }`
      (mirrors `regenerateProposal`).
- [x] Null/bounds-safe read:
      `var rel = p.relation_changes && p.relation_changes[idx];`
      `if (!rel) { showToast('This relation no longer exists — the queue may have refreshed.', 'error'); return; }`
- [x] `confirm()` before the delete POST, text mirroring the relation row
      (owner if present, `-- type --> target`), e.g.
      `confirm('Delete relation "' + rel.relation + '" → "' + rel.target_name + '"?')`.
- [x] Existing tail unchanged: apiCall error toast, identity re-validation via
      `findProposalIndex(pid)`, `loadKnownTypes()` refresh.
- [x] **No new `beginApply` guard** — scope stays on M12/M13 (fast local POST;
      confirm dialog covers the double-click window). Keeps existing test
      counts (`beginApply == 5`, `findProposalIndex == 8`) valid.

### 3. Held-key hardening (main.js)

- [x] **Decision (user): add `if (e.repeat) return;`** in the keydown handler
      (next to the existing modifier guard): OS key-repeat while a native
      `confirm()` is open queues events; answering "Cancel" re-fires `r` →
      confirm spam. One-liner; also stops runaway `n`/`p` navigation.

### 4. Tests

- [x] Python source assertions — new class in `tests/test_review/test_review_web.py`
      (pattern: `TestUnsavedEditGuard` fetches `/static/js/*.js` and asserts):
      rejectCurrent has `confirm(` + `showLoading(` + `.catch(` +
      `showToast('Rejected', 'warning')`; deleteRelation has the null-guard
      toast + `confirm(`; main.js has `e.repeat`. Verified: no existing test
      counts `showLoading`/`hideLoading`/`confirm(`/`Rejected` occurrences, and
      the edits add no new `beginApply`/`findProposalIndex`/`confirmDiscardEdits`
      sites, so `beginApply()==5`, `findProposalIndex(pid)==8`,
      `autoSaveEditsIfDirty()==3` counts stay valid.
- [x] Bun behavior test `tests/js/destructive-guards.test.js` (+ extend
      `tests/js/helpers/dom-stubs.js` so `getElementById('toast')`/
      `'loadingOverlay'` return permissive stubs; stub `globalThis.fetch` and
      `window.confirm`):
      - deleteRelation with stale index → no fetch, error toast;
      - confirm declined → no fetch;
      - confirm accepted → fetch called with `action: 'delete'`.
- [x] `ruff check .` + `pytest` + `bun test`.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/actions.js` — `rejectCurrent`, `deleteRelation`
- `kanka_wiki_updater/review/web/static/js/main.js` — keydown `e.repeat` guard (Q3)
- `tests/test_review/test_review_web.py` — new source-assertion class
- `tests/js/helpers/dom-stubs.js` + `tests/js/destructive-guards.test.js` — bun coverage

## Reuse

- Native `confirm()` pattern: `batchApproveJournal` (actions.js), `regenerateProposal`
  guard ordering (`confirmDiscardEdits` → `cancelEdit` → `beginApply`).
- `showToast`/`showLoading`/`hideLoading` (ui.js), `apiCall` (api.js),
  `findProposalIndex`/`beginApply`/`endApply` (state.js).
- Test harness: `TestUnsavedEditGuard._get_js` source-assertion pattern;
  `tests/js/helpers/dom-stubs.js` bun DOM stubs.

## Verification

- `ruff check .` (no Python changes expected), `pytest tests/test_review/`, `bun test`.
- Manual (web UI at 127.0.0.1:5555):
  - Press `r` on a pending proposal → confirm with entity name; Cancel → nothing
    changes; OK → brief loading overlay, proposal rejected, warning-styled toast,
    advances.
  - Hold `r` ~2 s → at most one confirm dialog (e.repeat guard).
  - Relation card → Delete → confirm with relation details; Cancel → intact;
    OK → relation removed, toast.
  - No stray-overlay regression: reject while placeholder-resolve overlay is up
    (hard to trigger manually; bun test covers the null path).

## Out of scope

- Undo affordance for reject (no un-reject endpoint exists — `REVIEW_STATUSES`
  has no `pending`; would need new server work).
- In-flight guard for deleteRelation/addRelation (H2 item already shipped for
  apply paths; relation POSTs are fast local queue writes).