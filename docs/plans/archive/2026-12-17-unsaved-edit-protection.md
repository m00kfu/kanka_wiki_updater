# Unsaved-edit protection across all exit paths (UI audit H3, item 9)

## Context

UI audit 2026-12-17 finding **H3** (`.docs/ui-audit-2026-12-17.md:106`): unsaved
synopsis edits are silently discarded on every exit path except Escape. Items 1–8
of the audit's suggested order already shipped (`cf21c31`, `844f19c`, `63fe514`);
this is item 9.

Only Escape confirms discards (`static/js/main.js:366-372`). Every other path throws
edits away silently:

| Exit path | Code | Current behavior |
|---|---|---|
| Click another proposal | `actions.js` `selectProposal` — `if (state.editingField) cancelEdit();` (placeholder + normal branch) | silent discard |
| Switch tab | `main.js:41` `switchTab` — `if (state.editingField) cancelEdit();` | silent discard |
| Regenerate (mouse click; `g` key is blocked while editing) | `actions.js` `regenerateProposal` — no editing check; landing re-render overwrites textarea with new LLM output | silent discard |
| "Review new proposals" | `actions.js` `reviewNewProposals` — resets selection, no editing check | silent discard |
| Cancel button | `cancelEditBtn` → `cancelEdit` directly | silent discard (asymmetric with Escape) |
| Background refresh | SSE `proposal_pushed` → `loadProposals` → `renderContent` rebuilds textarea from server data | involuntary silent loss |
| Browser close/reload | no `beforeunload` | silent loss |
| Approve / synopsis / reject | `actions.js` | ✅ auto-saves — **but** if the auto-save POST fails, the stale synopsis is still applied |

Dirty state is already tracked: `startEdit` captures `state.editingOriginal`
(`actions.js:355-363`); Escape compares `editor.value !== state.editingOriginal`.

## User decisions (2026-12-17)

1. **Navigation exits** (proposal click / tab switch / review-new): **confirm-discard
   only** — `confirm('Discard unsaved changes?')`; OK discards + proceeds, Cancel stays.
2. **Regenerate**: confirm-discard with regenerate-specific wording
   (`'Regenerating will discard your unsaved edits. Continue?'`); Cancel aborts.
3. **Scope**: all three additions — `beforeunload` guard, editor-value preservation
   across background re-renders, Cancel-button confirm (consistency with Escape).

## Approach

All guard logic lives in `actions.js` (owner of edit mode); `main.js`/`review.js`
consume it. The guard is a pure decision (no state mutation) so a declined confirm
leaves the caller's state untouched — callers must place it **before** any mutation.

### 1. Guard helpers — `actions.js` (new, in the ── Editor ── section)

```js
export function hasUnsavedEdits() {
  if (!state.editingField) return false;
  var editor = document.getElementById('synopsisEditor');
  if (!editor) return false;
  return editor.value !== state.editingOriginal;
}

// Returns true when the caller may proceed (not editing, clean, or user
// confirmed). False = user chose to stay — caller MUST abort its exit action.
export function confirmDiscardEdits(message) {
  if (!hasUnsavedEdits()) return true;
  return confirm(message || 'Discard unsaved changes?');
}

// Apply-path auto-save: only POSTs when the editor is actually dirty; false
// when the save could not complete (caller aborts instead of applying stale).
async function autoSaveEditsIfDirty() {
  if (!state.editingField || !hasUnsavedEdits()) return true;
  return await saveEdit();
}
```

### 2. Exit-path wiring (guard first, then existing clean-exit `cancelEdit`)

- **`selectProposal`** (`actions.js`): `if (!confirmDiscardEdits()) return;` at the
  very top — before ANY mutation (it mutates `state.selectedIndex`/tree state early).
  Covers both the placeholder and normal branches. Existing
  `if (state.editingField) cancelEdit();` lines stay (they handle clean/confirmed).
- **`switchTab`** (`main.js`): replace `if (state.editingField) cancelEdit();` with
  `if (!confirmDiscardEdits()) return;` + keep the cancelEdit line.
- **`reviewNewProposals`** (`actions.js`): guard at top, then existing flow.
- **`regenerateProposal`** (`actions.js`): guard (custom message) after the
  `currentProposalId()` check, **before** `beginApply()`/`showLoading`, then
  `if (state.editingField) cancelEdit();`.
- **Escape handler** (`main.js:366-372`): dedupe onto the guard —
  `if (confirmDiscardEdits()) cancelEdit();` (old inline editor/confirm logic removed).
- **Cancel button** (`main.js` `wireStaticHandlers`): `['cancelEditBtn', cancelEdit]`
  → guarded wrapper `function cancelEditGuarded() { if (confirmDiscardEdits()) cancelEdit(); }`.

### 3. Apply-path hardening (approve aborts when auto-save fails)

`approveAll` / `approveSynopsisOnly` / `rejectCurrent` currently do
`if (state.editingField) await saveEdit();` — a failed save still applies the stale
synopsis to Kanka. Change to:

```js
if (!(await autoSaveEditsIfDirty())) {
  showToast('Could not save your edits — action aborted.', 'error');
  return; // finally releases the apply lock
}
```

`saveEdit` (`actions.js:365-390`) gains explicit return values: `false` on the early
exits and save failure, `true` when the POST returned a proposal (the write/identity
re-validation body is unchanged). Side effect: clean editors no longer trigger a
pointless POST.

### 4. Editor preservation across background re-renders — `review.js` + `state.js`

`renderContent` rebuilds the textarea from `stripHtml(currentText)` every time, so a
background `loadProposals()` (SSE `proposal_pushed` during sync) or the placeholder
resolver landing wipes unsaved text. Track what is being edited:

- `state.js`: add `editingKey: null` — stable identity `journal::entity_name`
  (same format as tree `selected_id`), set in `startEdit` from the selected proposal.
- `review.js` (~:282-286, textarea branch): preserve the live value when the pane is
  re-rendering the SAME proposal; the key check prevents carrying text across a
  selection change (e.g. `_advance` after an approve whose auto-save failed):

```js
var editingKey = (p.source_journal || 'Uncategorized') + '::' + p.entity_name;
var existingEditor = document.getElementById('synopsisEditor'); // still in DOM pre-replaceChildren
textarea.value = existingEditor && state.editingKey === editingKey
  ? existingEditor.value
  : stripHtml(currentText || '');
```

### 5. `beforeunload` guard — `main.js`

```js
window.addEventListener('beforeunload', function (e) {
  if (!hasUnsavedEdits()) return;
  e.preventDefault();
  e.returnValue = ''; // standard cross-browser leave prompt
});
```

(`q` → `window.close()` is unreachable while editing — the keydown handler early-
returns on `state.editingField`.)

### Known limitation (not addressed)

If the edited proposal disappears mid-edit (e.g. approved elsewhere) `loadProposals`
clears the selection and the pane goes empty — the textarea is gone with it. Rare;
out of H3 scope.

## Files to modify

- `kanka_wiki_updater/review/web/static/js/actions.js` — guard helpers; `selectProposal`,
  `reviewNewProposals`, `regenerateProposal` wiring; `saveEdit` return values;
  `autoSaveEditsIfDirty` in the three apply paths; `startEdit` sets `state.editingKey`.
- `kanka_wiki_updater/review/web/static/js/main.js` — `switchTab`, Escape handler,
  cancel-button wrapper, `beforeunload` listener.
- `kanka_wiki_updater/review/web/static/js/review.js` — textarea preservation in `renderContent`.
- `kanka_wiki_updater/review/web/static/js/state.js` — `editingKey` state field.
- `tests/js/unsaved-edit-guard.test.js` (new) — bun pure-logic tests for
  `hasUnsavedEdits`/`confirmDiscardEdits` with `globalThis.document`/`confirm` stubs
  (established pattern: `tests/js/tree-state.test.js` stubs `globalThis.fetch`; all
  JS modules import cleanly under bun — DOM access is function-local only).
- `tests/test_review/test_review_web.py` — new `TestUnsavedEditGuard` source-assertion
  class (convention: existing frontend tests assert module source strings).

## Reuse

- `state.editingField` / `state.editingOriginal` (`state.js:26-27`) — existing dirty tracking.
- `saveEdit()` (`actions.js:365`) — existing auto-save with identity re-validation.
- `currentProposalId()` / tree `selected_id` key format (`journal::entity_name`) —
  reused for `editingKey`.
- Escape confirm pattern (`main.js:366-372`) — behavior being generalized.
- GitNexus `impact` on each touched symbol before editing (repo rule); `detect_changes`
  before commit.

## Steps

- [x] 1. GitNexus impact analysis on `selectProposal`, `switchTab`, `cancelEdit`,
      `saveEdit`, `regenerateProposal`, `reviewNewProposals`, `renderContent`, `startEdit`.
- [x] 2. `state.js`: add `editingKey`.
- [x] 3. `actions.js`: guard helpers + `startEdit` key + exit-path wiring +
      `saveEdit` returns + `autoSaveEditsIfDirty` in the three apply paths.
- [x] 4. `main.js`: `switchTab` guard, Escape dedupe, cancel-button wrapper,
      `beforeunload`.
- [x] 5. `review.js`: textarea preservation.
- [x] 6. Tests: new `tests/js/unsaved-edit-guard.test.js`; `TestUnsavedEditGuard` in
      `test_review_web.py` (guard presence, call-site counts: 3× `if
      (!confirmDiscardEdits()) return;` in actions.js + 1× in main.js, regenerate
      custom message, beforeunload, preservation key check). Verify existing count
      assertions stay green (`beginApply`×5, `findProposalIndex(pid)`×8).
- [x] 7. `ruff check .` + `pytest tests/test_review/test_review_web.py` + `bun test`;
      manual walkthrough.

## Verification

Manual (each path with a dirty editor):
1. Edit → click another proposal → confirm shown; OK navigates + discards; Cancel stays editing.
2. Edit → switch tab → same; edit state gone after OK, intact after Cancel.
3. Edit → click Regenerate → regenerate-worded confirm; OK discards + regenerates.
4. Edit → "Review new proposals" → guarded.
5. Edit → Cancel button / Escape → both confirm identically.
6. Edit → Approve with edits → saves first (toast "Changes saved"), applies fresh text;
   kill the edit POST (or point at a bad route) → approve aborts with error toast, stays editing.
7. Edit during a running sync (SSE `proposal_pushed` fires) → typed text survives the
   background refresh.
8. Edit → close/reload tab → browser leave prompt.
9. Clean editor → no prompts anywhere.
10. Placeholder proposal (no id) while editing → confirm-discard works (no save possible).

Automated: `bun test`, `pytest tests/test_review/test_review_web.py`, full `pytest`,
`ruff check .`; GitNexus `detect_changes` before commit.