// main.js — entry point: wires static handlers, the delegated click
// dispatcher, keyboard shortcuts, tab switching, and the proposal refresh
// orchestration (loadProposals). Loaded as <script type="module"> from
// index.html; server data arrives via window.APP_DATA (see state.js).
import {
  approveAll,
  approveSynopsisOnly,
  batchApproveJournal,
  cancelEdit,
  confirmDiscardEdits,
  deleteRelation,
  addRelation,
  hasUnsavedEdits,
  regenerateProposal,
  rejectCurrent,
  reviewNewProposals,
  saveEdit,
  selectProposal,
  startEdit,
} from './actions.js';
import { loadEntities, loadKnownTypes } from './datalists.js';
import { renderContent, toggleDiffView } from './review.js';
import {
  _addJournalGroup,
  _renderSyncContent,
  closeErrorDetail,
  loadAppliedJournals,
  loadSkippedEntities,
  reattachIfSyncRunning,
  regenerateSkippedEntity,
  retryJournal,
  revertJournal,
  runSync,
  setBadgeContent,
  stopElapsedTimer,
  toggleErrorDetail,
  updateSyncEntityCard,
  updateSyncPhaseHint,
} from './sync.js';
import { applyDefaultExpandState, beginProposalsLoad, endProposalsLoad, getCurrentExpanded, getCurrentSelectedId, getVisibleIndices, hooks, proposals, state } from './state.js';
import { applyServerTreeState, flushTreeState, renderSidebar, saveTreeState, toggleJournalGroup, updateStats } from './tree.js';
import { hideShortcuts, showToast, toggleShortcuts, updateSyncIndicator } from './ui.js';

export function switchTab(tab) {
  if (tab === state.currentTab) return;
  if (!confirmDiscardEdits()) return; // H3: confirm before discarding unsaved edits
  if (state.editingField) cancelEdit();
  // Save current tab's selection before switching
  saveTreeState();
  state.currentTab = tab;
  state.selectedIndex = null;
  if (tab === 'sync') {
    loadAppliedJournals();
    loadSkippedEntities();
  }
  if (!state.treeState.per_tab[state.currentTab]) {
    state.treeState.per_tab[state.currentTab] = { expanded: [], selected_id: null };
  }
  state.treeState.per_tab[state.currentTab].selected_id = null; // clear for new tab
  applyDefaultExpandState();
  renderSidebar();
  renderContent();
}

// ── Proposal loading ────────────────────────────────────

export function loadProposals() {
  if (!beginProposalsLoad()) return; // coalesce overlapping calls (M1)
  // Returns the load chain (resolves after the queue is fetched, merged and
  // re-rendered; never rejects) so boot code can await a real ordering point.
  // When coalesced the first caller's in-flight chain owns the reload.
  return flushTreeState() // persist pending tree-state before the refetch (H5)
    .then(function () {
      return Promise.all([
        fetch('/api/proposals').then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        }),
        fetch('/api/tree-state')
          .then(function (r) {
            return r.json();
          })
          .catch(function () {
            return null; // fetch failed → keep local treeState (no wipe)
          }),
      ]);
    })
    .then(function (results) {
      var proposalsData = results[0];
      applyServerTreeState(results[1]); // merge, not replace (H5)

      // Resolve a placeholder's real journal via syncEntities.
      function resolvePlaceholderJournal(p) {
        if (p.source_journal !== 'Syncing...') return p.source_journal;
        for (var sk in state.syncEntities) {
          if (state.syncEntities[sk]._meta) continue;
          if (state.syncEntities[sk].name === p.entity_name && state.syncEntities[sk].journal_name) {
            return state.syncEntities[sk].journal_name;
          }
        }
        return 'Syncing...';
      }

      var serverMap = {};
      for (var si = 0; si < proposalsData.length; si++) {
        var key = proposalsData[si].entity_name.toLowerCase();
        if (!serverMap[key]) {
          serverMap[key] = [];
        }
        serverMap[key].push(proposalsData[si]);
      }

      // Replace ALL matching proposals with fresh server data (not just
      // placeholders).  This ensures that entries rendered from the initial
      // Jinja payload — which may be missing fields populated later by the
      // LLM pipeline — get updated to their complete form.
      for (var pi = 0; pi < proposals.length; pi++) {
        var pKey = proposals[pi].entity_name.toLowerCase();
        var resolvedJournal = resolvePlaceholderJournal(proposals[pi]);
        if (serverMap[pKey]) {
          // Find the server proposal that matches both name and journal.
          var match = null;
          for (var sm = 0; sm < serverMap[pKey].length; sm++) {
            if (serverMap[pKey][sm].source_journal === resolvedJournal) {
              match = serverMap[pKey][sm];
              break;
            }
          }
          // For placeholder entries, do NOT fall back to a wrong-journal copy.
          // If no exact journal match exists the server may still be catching up
          // (SSE lags behind disk writes); keep the placeholder in place.
          if (proposals[pi]._sync_placeholder) {
            if (match) proposals[pi] = match;
            // else: keep placeholder — it will resolve when data arrives.
          } else {
            proposals[pi] = match || serverMap[pKey][0]; // fallback to first for non-placeholders
          }
        }
      }

      // Append server proposals that have no local counterpart (e.g. ones
      // created by entity regeneration while this page was open).  Without
      // this, brand-new proposals only appear after a manual page refresh.
      var localKeys = {};
      for (var lk = 0; lk < proposals.length; lk++) {
        localKeys[proposals[lk].entity_name.toLowerCase() + '::' + resolvePlaceholderJournal(proposals[lk])] = true;
      }
      for (var sj = 0; sj < proposalsData.length; sj++) {
        var sp = proposalsData[sj];
        var spKey = sp.entity_name.toLowerCase();
        if (localKeys[spKey + '::' + sp.source_journal]) continue;
        // Skip if an unresolved placeholder for the same entity exists —
        // the server may still be catching up (SSE lags behind disk writes).
        var hasPlaceholder = false;
        for (var ph = 0; ph < proposals.length; ph++) {
          if (proposals[ph]._sync_placeholder && proposals[ph].entity_name.toLowerCase() === spKey) {
            hasPlaceholder = true;
            break;
          }
        }
        if (hasPlaceholder) continue;
        proposals.push(sp);
        localKeys[spKey + '::' + sp.source_journal] = true;
      }

      // Auto-expand journal groups for pending proposals on the 'new' tab.
      // This ensures newly-synced proposals appear under an expanded journal,
      // even after loadProposals() resets treeState from the server.
      if (state.currentTab === 'new') {
        var expanded = getCurrentExpanded();
        for (var pi3 = 0; pi3 < proposals.length; pi3++) {
          var p2 = proposals[pi3];
          if (p2.status !== 'pending') continue;
          var jName2 = p2.source_journal || 'Uncategorized';
          if (expanded.indexOf(jName2) === -1) {
            expanded.push(jName2);
          }
        }
      }

      // Restore selection by stable ID from current tab's state (not raw index).
      // If the saved ID used 'Syncing...' as journal, try resolving via
      // syncEntities so we still find the proposal after it was replaced.
      state.selectedIndex = null;
      var savedSelectedId = getCurrentSelectedId();
      if (savedSelectedId !== null) {
        for (var i = 0; i < proposals.length; i++) {
          var p = proposals[i];
          var jName = p.source_journal || 'Uncategorized';
          var id = jName + '::' + p.entity_name;
          if (id === savedSelectedId) {
            state.selectedIndex = i;
            break;
          }
        }
        // Fallback: try resolving the journal part of savedSelectedId via
        // syncEntities in case it was saved with 'Syncing...' before Phase 1 data arrived.
        if (state.selectedIndex === null && savedSelectedId.indexOf('::') !== -1) {
          var savedParts = savedSelectedId.split('::');
          var savedEntityName = savedParts.pop();
          var savedJournalPart = savedParts.join('::');
          for (var i2 = 0; i2 < proposals.length; i2++) {
            if (proposals[i2].entity_name !== savedEntityName) continue;
            var rj = resolvePlaceholderJournal(proposals[i2]);
            if ((savedJournalPart === 'Syncing...' && rj !== 'Uncategorized') || savedJournalPart === rj) {
              state.selectedIndex = i2;
              break;
            }
          }
        }
      }

      // Visibility check: if restored selection points to a proposal not visible in this tab, clear it
      var visIndices = getVisibleIndices(proposals, state.currentTab);
      if (state.selectedIndex !== null && visIndices.indexOf(state.selectedIndex) === -1) {
        state.selectedIndex = null;
        if (state.treeState.per_tab[state.currentTab]) {
          state.treeState.per_tab[state.currentTab].selected_id = null;
          saveTreeState();
        }
      }

      applyDefaultExpandState();

      updateStats();
      renderSidebar();
      renderContent();
    })
    .catch(function (e) {
      // M9: surface queue-fetch failures instead of silently keeping stale data
      showToast('Could not refresh the proposal queue: ' + (e && e.message ? e.message : e), 'error');
    })
    .then(function () {
      if (endProposalsLoad()) return loadProposals(); // trailing coalesced reload
    });
}

// ── Delegated click dispatcher ───────────────────────────
//
// Replaces inline onclick string handlers: rendered HTML carries
// data-action + data-* params and one document-level listener dispatches.
// closest() picks the innermost action element, so nested actions (journal
// header vs its batch-approve button) need no stopPropagation.

document.addEventListener('click', function (e) {
  var el = e.target.closest('[data-action]');
  if (!el) return;
  var ds = el.dataset;
  switch (ds.action) {
    case 'switch-tab':
      switchTab(ds.tab);
      break;
    case 'toggle-journal':
      toggleJournalGroup(ds.journal);
      break;
    case 'batch-approve':
      batchApproveJournal(ds.journal);
      break;
    case 'select-proposal':
      selectProposal(parseInt(ds.index, 10));
      break;
    case 'regenerate':
      regenerateProposal();
      break;
    case 'toggle-diff':
      toggleDiffView();
      break;
    case 'edit':
      startEdit(ds.field);
      break;
    case 'delete-relation':
      deleteRelation(parseInt(ds.index, 10));
      break;
    case 'add-relation':
      addRelation();
      break;
    case 'run-sync':
      runSync();
      break;
    case 'retry-journal':
      retryJournal(ds.journal);
      break;
    case 'toggle-error':
      toggleErrorDetail(el);
      break;
    case 'close-error':
      closeErrorDetail(ds.key);
      break;
    case 'revert-journal':
      revertJournal(ds.key);
      break;
    case 'regen-skipped':
      regenerateSkippedEntity(ds.journal, ds.entity, el);
      break;
    case 'review-new':
      reviewNewProposals();
      break;
  }
});

// ── Delegated Enter/Space activation (M23) ─────────────────
//
// Mirrors the click dispatcher above: one document-level listener feeds the
// same data-action handlers, so keyboard-only users can operate focusable
// non-buttons (proposal <li> items — journal headers, draft lines and error
// controls are native <button>s and activate natively). el.click() reuses the
// click dispatcher — zero duplicated action logic.

document.addEventListener('keydown', function (e) {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  if (e.repeat) return; // key-repeat must not queue duplicate activations (cf. M12 hardening in the shortcut handler)
  var el = e.target.closest && e.target.closest('[data-action]');
  if (!el) return;
  var tag = e.target.tagName; // native controls already activate on Enter/Space
  if (tag === 'BUTTON' || tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'A') return;
  e.preventDefault(); // Space would scroll the page
  el.click(); // reuses the click dispatcher — no duplicated action logic
});

// Static action-bar / edit-banner buttons: wired once at startup (no inline
// onclick in index.html).
function wireStaticHandlers() {
  // H3: the Cancel button must confirm discards like Escape does.
  function cancelEditGuarded() {
    if (confirmDiscardEdits()) cancelEdit();
  }
  // M11: disable async action-bar buttons while their request is in flight —
  // the mouse path gets the same visual feedback the keyboard path gets from
  // the beginApply guard (state.js). Re-enable when the handler settles; early
  // returns (confirm declined, lost apply race) settle within a microtask.
  function wireInFlight(el, fn) {
    el.addEventListener('click', function () {
      el.disabled = true;
      Promise.resolve(fn()).finally(function () {
        el.disabled = false;
      });
    });
  }
  // [id, handler, inFlight?] — inFlight only for handlers that kick off async work.
  var wiring = [
    ['saveEditBtn', saveEdit, true],
    ['cancelEditBtn', cancelEditGuarded], // synchronous local UI
    ['approveBtn', approveAll, true],
    ['approveSynopsisBtn', approveSynopsisOnly, true],
    ['regenerateBtn', regenerateProposal, true],
    ['rejectBtn', rejectCurrent, true],
    ['shortcutToggle', toggleShortcuts], // synchronous local UI
  ];
  for (var i = 0; i < wiring.length; i++) {
    var el = document.getElementById(wiring[i][0]);
    if (!el) continue;
    if (wiring[i][2]) wireInFlight(el, wiring[i][1]);
    else el.addEventListener('click', wiring[i][1]);
  }
}

// ── Keyboard shortcuts ────────────────────────────────────

// n/p navigation, mail-client style (cf. Gmail j/k): with nothing selected
// (or the current selection not visible in this tab) n jumps to the first
// visible proposal and p to the last; otherwise step forward/backward within
// the visible list. Empty visible list → no-op.  (Audit item 21: the old
// indexOf-vs-null comparisons were dead — indexOf returns -1, never null —
// which made n/p asymmetric.)
function moveSelection(step) {
  var visible = getVisibleIndices(proposals, state.currentTab);
  if (visible.length === 0) return;
  var pos = visible.indexOf(state.selectedIndex); // -1 when nothing selected / not visible
  if (pos === -1) {
    state.selectedIndex = step > 0 ? visible[0] : visible[visible.length - 1];
  } else if (pos + step >= 0 && pos + step <= visible.length - 1) {
    state.selectedIndex = visible[pos + step];
  } else {
    return; // already at the first/last visible proposal
  }
  renderSidebar();
  renderContent();
}

document.addEventListener('keydown', function (e) {
  if (state.editingField || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
  // Ignore browser/command shortcuts (Ctrl/Cmd+A select-all must NOT approve a
  // proposal to the live wiki, Cmd/Ctrl+R reload must NOT reject, etc.).
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  // Ignore OS key-repeat (audit M12 hardening): a held destructive key (r/a/s/g)
  // queues repeat events while a native confirm() is open — answering "Cancel"
  // would re-fire the shortcut and spam the dialog. Also stops runaway n/p.
  if (e.repeat) return;

  switch (e.key.toLowerCase()) {
    case 'n':
      moveSelection(1);
      break;
    case 'p':
      moveSelection(-1);
      break;
    case 'e':
      e.preventDefault();
      if (!state.editingField) startEdit('synopsis');
      break;
    case 'a':
      approveAll();
      break;
    case 's':
      approveSynopsisOnly();
      break;
    case 'r':
      rejectCurrent();
      break;
    case 'g':
      regenerateProposal();
      break;
    case 'q':
      // window.close() only works on script-opened tabs; in a tab the user
      // opened directly it's a silent no-op. If the close succeeded the page
      // is gone and this toast is never seen — otherwise say why nothing
      // happened instead of leaving the keypress unexplained (UI audit 31).
      window.close();
      showToast('Close blocked by the browser — this tab wasn\u2019t opened by the app, so close it manually.', 'warning');
      break;
  }
});

// Close shortcuts dropdown when clicking outside
document.addEventListener('click', function (e) {
  var dd = document.getElementById('shortcutsDropdown');
  var btn = document.getElementById('shortcutToggle');
  if (dd && dd.classList.contains('visible') && !dd.contains(e.target) && !btn.contains(e.target)) {
    hideShortcuts();
  }
});

// ── Escape key to cancel editing ──────────────────────────

document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') hideShortcuts();
  if (e.key !== 'Escape' || !state.editingField) return;
  if (confirmDiscardEdits()) cancelEdit();
});

// ── Unsaved-edit leave guard (H3) ────────────────────────

// Warn before closing/reloading the tab while unsaved edits are pending.
window.addEventListener('beforeunload', function (e) {
  if (!hasUnsavedEdits()) return;
  e.preventDefault();
  e.returnValue = ''; // standard cross-browser leave prompt
});

// ── Init ──────────────────────────────────────────────────

// Wire cross-module callbacks (breaks import cycles; see state.js hooks).
// Called once at boot, first thing in initApp, so every hooks.* assignment
// lands before any render or event handler can invoke them — the ~25 call
// sites in sync-stream.js/sync.js/actions.js/review.js stay unguarded.
function wireHooks() {
  hooks.loadProposals = loadProposals;
  hooks.renderSyncContent = _renderSyncContent;
  hooks.addJournalGroup = _addJournalGroup;
  hooks.setBadgeContent = setBadgeContent;
  hooks.stopElapsedTimer = stopElapsedTimer;
  hooks.loadSkippedEntities = loadSkippedEntities;
  hooks.loadAppliedJournals = loadAppliedJournals;
  hooks.updateSyncEntityCard = updateSyncEntityCard;
  hooks.updateSyncPhaseHint = updateSyncPhaseHint;
}

async function initApp() {
  wireHooks(); // must run before any render/handler can call hooks.*
  wireStaticHandlers();
  // loadProposals returns its chain (or undefined when coalesced behind an
  // in-flight load — await treats that as already-settled), so this await
  // really waits for the first queue render instead of resolving instantly.
  await Promise.all([
    loadKnownTypes().catch(function () {
      /* empty datalist is fine */
    }),
    loadProposals(),
  ]);
  loadEntities(); // fire-and-forget, parallel with loadKnownTypes
  reattachIfSyncRunning(); // M17b: fire-and-forget — adopt a sync/retry job still running after a reload
}

initApp();

// M17a: one 5 s tick refreshes both the header stats and the background
// sync indicator — updateSyncIndicator previously had zero callers, so the
// header spinner/bar never appeared or hid on its own.
setInterval(function () {
  // Nothing is visible while the tab is backgrounded — skip the DOM churn
  // entirely; the next visible tick (≤5 s later) refreshes both (UI audit 31).
  if (document.hidden) return;
  updateStats();
  updateSyncIndicator();
}, 5000);