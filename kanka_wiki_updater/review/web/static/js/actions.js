// actions.js — proposal actions: approve/reject/regenerate, edit mode,
// relations, selection, navigation. Placeholder resolution matches by
// name + resolved journal (see tests/test_sync/test_placeholder_bug_fix.py).
import { apiCall } from './api.js';
import { loadEntities, loadKnownTypes } from './datalists.js';
import { renderContent } from './review.js';
import { stopElapsedTimer } from './sync.js';
import { beginApply, currentProposalId, endApply, findProposalIndex, getCurrentExpanded, getVisibleIndices, hooks, proposals, state } from './state.js';
import { renderSidebar, saveTreeState } from './tree.js';
import { hideLoading, showLoading, showToast } from './ui.js';

export async function selectProposal(i) {
  // H3: navigation exits confirm before discarding — before ANY mutation
  // (this function writes state.selectedIndex / tree state early).
  if (!confirmDiscardEdits()) return;
  // Resolve sync-placeholder proposals by fetching full data from server
  if (proposals[i] && proposals[i]._sync_placeholder) {
    // Placeholders have no proposal_id, so identity is the object reference:
    // a loadProposals() refresh during the fetch replaces array contents and
    // must not let this landing write over whatever moved into slot i.
    var ph = proposals[i];
    var phName = ph.entity_name;
    showLoading('Resolving proposal...', 'Fetching full data for: ' + phName);

    var result = await apiCall('/api/proposals', 'GET');
    hideLoading();
    if (!result) return;

    var idx = proposals.indexOf(ph);
    if (idx === -1) return; // placeholder replaced/removed mid-flight — the refresh reconciled the view

    // Determine the real journal for matching:
    // 1. If already resolved (not 'Syncing...'), use it directly.
    // 2. Otherwise, look up via syncEntities (entity_progress events).
    var placeholderJournal = ph.source_journal;
    var realJournalForMatch = placeholderJournal;
    if (realJournalForMatch === 'Syncing...') {
      for (var sk in state.syncEntities) {
        if (state.syncEntities[sk]._meta) continue;
        if (state.syncEntities[sk].name === phName && state.syncEntities[sk].journal_name) {
          realJournalForMatch = state.syncEntities[sk].journal_name;
          break;
        }
      }
    }

    // Find the resolved proposal in the server response, matching name + journal.
    for (var j = 0; j < result.length; j++) {
      if (result[j].entity_name === phName && !result[j]._sync_placeholder) {
        var matchJournal = result[j].source_journal || '';
        // Match by the resolved real journal when possible.
        if (
          (realJournalForMatch && matchJournal === realJournalForMatch) ||
          (!realJournalForMatch && matchJournal === placeholderJournal)
        ) {
          proposals[idx] = result[j];
          state.selectedIndex = idx;
          renderSidebar();
          if (state.editingField) cancelEdit();
          renderContent();
          showToast('Proposal loaded', 'success');
          return;
        }
      }
    }

    // If not found yet, the sync may still be running — keep placeholder selected.
    // Do NOT fall through to a wrong-journal match.  The saved selection id
    // uses the resolved journal so it will match once the real data arrives.
    state.selectedIndex = idx;
    renderSidebar();
    if (state.editingField) cancelEdit();
    renderContent();
    return;
  }

  // Set selection and auto-expand the containing journal group
  state.selectedIndex = i;
  var p = proposals[i];
  var jName = p.source_journal || 'Uncategorized';
  if (!state.treeState.per_tab[state.currentTab]) {
    state.treeState.per_tab[state.currentTab] = { expanded: [], selected_id: null };
  }
  state.treeState.per_tab[state.currentTab].selected_id = jName + '::' + p.entity_name; // stable identifier per tab
  var expanded = getCurrentExpanded();
  if (expanded.indexOf(jName) === -1) {
    expanded.push(jName);
  }
  saveTreeState();

  if (state.editingField) cancelEdit();
  renderSidebar();
  renderContent();
}

export async function approveAll() {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  // In-flight guard: the overlay blocks clicks but not the keyboard, so a/s
  // re-fire while a slow Kanka apply is running (shared with batch approve).
  if (!beginApply()) return;
  try {
    // H3: auto-save dirty edits first; abort instead of applying a stale synopsis.
    if (!(await autoSaveEditsIfDirty())) {
      showToast('Could not save your edits — action aborted.', 'error');
      return; // finally releases the apply lock
    }
    var oldIndex = state.selectedIndex;
    showLoading('Approving proposal...', 'This may take a moment while changes are synced to Kanka.');
    await apiCall('/api/proposals/' + pid + '/status', 'POST', { status: 'approved_all' })
      .then(async function (data) {
        hideLoading();
        if (!data) return;
        // Identity re-validation: the selection may have moved during the slow
        // POST (keyboard n/p). Only write when the applied proposal is still
        // selected; the queue refresh below reconciles from the server anyway.
        var wIdx = findProposalIndex(pid);
        if (wIdx !== -1 && wIdx === state.selectedIndex) {
          proposals[wIdx] = data.proposal;
        }
        // M22: a new_entity approval creates Kanka entities (the only path
        // that does — nothing auto-publishes); refresh the entity autocomplete
        // so later relation targets can resolve the new name.
        if (data.proposal && data.proposal.proposal_type === 'new_entity') loadEntities();
        // Refresh the full proposal list from server before advancing so the
        // next item has complete data (proposed_entry, previous_entry, etc.)
        // rather than stale local state that would render "No changes".
        var fresh = await apiCall('/api/proposals', 'GET');
        if (fresh) {
          proposals.length = 0;
          for (var i = 0; i < fresh.length; i++) {
            proposals.push(fresh[i]);
          }
        }
        _advance(oldIndex);
        saveTreeState(); // persist current expand state alongside new proposal data
        if (data.sync) {
          if (data.sync.warnings && data.sync.warnings.length > 0) {
            showToast('Synced with warnings: ' + data.sync.message, 'warning');
          } else if (data.sync.ok) {
            showToast('Synced to Kanka: ' + data.sync.message, 'success');
          } else {
            showToast('Kanka sync failed: ' + data.sync.message, 'error');
          }
        } else {
          showToast('Proposal approved', 'success');
        }
      })
      .catch(function () {
        hideLoading();
      });
  } finally {
    endApply();
  }
}

// Batch-approve every pending proposal of one journal, applied sequentially
// through the existing per-proposal status endpoint (same trusted apply path
// as the per-proposal Approve button, incl. revert logging).
export async function batchApproveJournal(journalName) {
  // Shared in-flight guard: the batch and single-action apply paths mutually
  // exclude (beginApply/endApply in state.js).
  if (!beginApply()) return;
  try {
    await _batchApproveJournal(journalName);
  } finally {
    endApply();
  }
}

async function _batchApproveJournal(journalName) {

  // Refuse while a sync (or journal-retry) job is running: its placeholder
  // entries have no server queue slot and the queue is mutating underneath us.
  try {
    var stRes = await fetch('/api/sync/status');
    var st = await stRes.json();
    if (st && st.active) {
      showToast('A sync job is running — wait for it to finish before batch approving.', 'warning');
      return;
    }
  } catch (e) {
    /* status endpoint unreachable: fall through; placeholders skipped below */
  }

  var fresh;
  try {
    fresh = await (await fetch('/api/proposals')).json();
  } catch (e) {
    showToast('Could not load the proposal queue: ' + e.message, 'error');
    return;
  }

  // Targets resolve against the server queue by (entity_name, source_journal),
  // never by local array index (placeholders and reloads shift indices).
  // Each target carries the stable proposal_id used by the apply loop below.
  var targets = [];
  for (var i = 0; i < fresh.length; i++) {
    var p = fresh[i];
    if (p._sync_placeholder) continue;
    if (p.source_journal !== journalName) continue;
    if (p.status !== 'pending') continue;
    targets.push({ name: p.entity_name, type: p.proposal_type, id: p.proposal_id });
  }
  if (targets.length === 0) {
    showToast('No pending proposals for this journal.', 'warning');
    return;
  }
  // new_entity first so relation targets exist before updates reference them.
  targets.sort(function (a, b) {
    return (a.type === 'new_entity' ? 0 : 1) - (b.type === 'new_entity' ? 0 : 1);
  });

  var total = targets.length;
  if (!confirm('Apply all ' + total + ' proposal' + (total === 1 ? '' : 's') + ' for \u201C' + journalName + '\u201D to Kanka?')) return;

  showLoading('Approving 0/' + total, journalName);
  var textEl = document.getElementById('loadingText');
  var detailEl = document.getElementById('loadingDetail');
  var okCount = 0;
  var failed = [];
  var appliedNewEntity = false; // M22: refresh entity datalists iff a new_entity applied

  try {
    for (var t = 0; t < targets.length; t++) {
      var tgt = targets[t];
      if (textEl) textEl.textContent = 'Approving ' + (t + 1) + '/' + total;
      if (detailEl) detailEl.textContent = tgt.name;
      // Re-resolve each iteration: the queue can change between applies
      // (partial failures, concurrent edits). Proposal IDs are stable, so we
      // match by ID and re-check that the proposal is still pending.
      var queueNow;
      try {
        queueNow = await (await fetch('/api/proposals')).json();
      } catch (e) {
        failed.push(tgt.name + ' (queue unreadable)');
        continue;
      }
      var qp = null;
      for (var qi = 0; qi < queueNow.length; qi++) {
        if (queueNow[qi].proposal_id === tgt.id) {
          qp = queueNow[qi];
          break;
        }
      }
      if (!qp || qp.status !== 'pending') {
        failed.push(tgt.name + ' (no longer pending)');
        continue;
      }
      var res;
      try {
        res = await fetch('/api/proposals/' + qp.proposal_id + '/status', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: 'approved_all' }),
        });
      } catch (e) {
        failed.push(tgt.name + ' (network error)');
        continue;
      }
      if (res.ok) {
        okCount++;
        if (tgt.type === 'new_entity') appliedNewEntity = true;
        continue;
      }
      var errMsg = 'HTTP ' + res.status;
      try {
        var errBody = await res.json();
        if (errBody && errBody.sync_message) errMsg = errBody.sync_message;
        else if (errBody && errBody.error) errMsg = errBody.error;
      } catch (e2) {
        /* non-JSON error body */
      }
      failed.push(tgt.name + ' (' + errMsg + ')');
    }
  } finally {
    hideLoading();
  }

  hooks.loadProposals(); // refresh queue + tree-state and re-render
  // M22: new Kanka entities from applied new_entity proposals — refresh the
  // autocomplete once for the whole batch (single throttled fetch, rare path).
  if (appliedNewEntity) loadEntities();

  if (failed.length === 0) {
    showToast('Approved ' + okCount + '/' + total + ' for \u201C' + journalName + '\u201D', 'success');
  } else if (okCount > 0) {
    showToast('Approved ' + okCount + '/' + total + ' — failed: ' + failed.join('; '), 'warning');
  } else {
    showToast('Batch approve failed for \u201C' + journalName + '\u201D: ' + failed.join('; '), 'error');
  }
}

export async function approveSynopsisOnly() {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  // In-flight guard: the overlay blocks clicks but not the keyboard, so s
  // re-fires while a slow Kanka apply is running (shared with batch approve).
  if (!beginApply()) return;
  try {
    // H3: auto-save dirty edits first; abort instead of applying a stale synopsis.
    if (!(await autoSaveEditsIfDirty())) {
      showToast('Could not save your edits — action aborted.', 'error');
      return; // finally releases the apply lock
    }
    var oldIndex = state.selectedIndex;
    showLoading('Syncing synopsis to Kanka...', 'Updating the wiki entry.');
    await apiCall('/api/proposals/' + pid + '/status', 'POST', { status: 'approved_synopsis_only' })
      .then(async function (data) {
        hideLoading();
        if (!data) return;
        // Identity re-validation: the selection may have moved during the slow
        // POST (keyboard n/p). Only write when the applied proposal is still
        // selected; the queue refresh below reconciles from the server anyway.
        var wIdx = findProposalIndex(pid);
        if (wIdx !== -1 && wIdx === state.selectedIndex) {
          proposals[wIdx] = data.proposal;
        }
        // Refresh the full proposal list from server before advancing so the
        // next item has complete data (proposed_entry, previous_entry, etc.)
        // rather than stale local state that would render "No changes".
        var fresh = await apiCall('/api/proposals', 'GET');
        if (fresh) {
          proposals.length = 0;
          for (var i = 0; i < fresh.length; i++) {
            proposals.push(fresh[i]);
          }
        }
        _advance(oldIndex);
        saveTreeState(); // persist current expand state alongside new proposal data
        if (data.sync) {
          if (data.sync.warnings && data.sync.warnings.length > 0) {
            showToast('Synopsis synced with warnings: ' + data.sync.message, 'warning');
          } else if (data.sync.ok) {
            showToast('Synopsis synced to Kanka: ' + data.sync.message, 'success');
          } else {
            showToast('Kanka sync failed: ' + data.sync.message, 'error');
          }
        } else {
          showToast('Synopsis approved', 'success');
        }
      })
      .catch(function () {
        hideLoading();
      });
  } finally {
    endApply();
  }
}

export async function rejectCurrent() {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  // M12: reject is one keypress (r) away and destructive — confirm first,
  // before the apply lock (a declined confirm must not touch it), mirroring
  // regenerateProposal's guard order.
  var p = proposals[state.selectedIndex];
  var pName = p && p.entity_name ? p.entity_name : 'this proposal';
  if (!confirm('Reject the proposal for "' + pName + '"?')) return;
  // In-flight guard: the overlay blocks clicks but not the keyboard, so r
  // re-fires while a slow status POST is in flight (shared with batch approve).
  if (!beginApply()) return;
  try {
    var oldIndex = state.selectedIndex;
    // H3: auto-save dirty edits first; abort instead of rejecting stale text.
    if (!(await autoSaveEditsIfDirty())) {
      showToast('Could not save your edits — action aborted.', 'error');
      return; // finally releases the apply lock
    }
    // M12: paired loading overlay. The old code hid the overlay with no
    // matching show — a stray hide that could kill an unrelated overlay
    // (e.g. selectProposal's placeholder-resolution one).
    showLoading('Rejecting proposal...', 'Marking the proposal as rejected in the review queue.');
    await apiCall('/api/proposals/' + pid + '/status', 'POST', { status: 'rejected' })
      .then(async function (data) {
        hideLoading();
        if (!data) return;
        // Identity re-validation: the selection may have moved during the slow
        // POST (keyboard n/p). Only write when the rejected proposal is still
        // selected; the queue refresh below reconciles from the server anyway.
        var wIdx = findProposalIndex(pid);
        if (wIdx !== -1 && wIdx === state.selectedIndex) {
          proposals[wIdx] = data.proposal;
        }
        // Refresh the full proposal list from server before advancing.
        var fresh = await apiCall('/api/proposals', 'GET');
        if (fresh) {
          proposals.length = 0;
          for (var i = 0; i < fresh.length; i++) {
            proposals.push(fresh[i]);
          }
        }
        _advance(oldIndex);
        saveTreeState(); // persist current expand state alongside new proposal data
        // A rejected proposal is a normal outcome, not a failure — warning
        // styling (audit: red "Rejected" compounded M12's misclick risk).
        showToast('Rejected', 'warning');
      })
      .catch(function () {
        hideLoading();
      });
  } finally {
    endApply();
  }
}

function _advance(fromIndex) {
  var visible = getVisibleIndices(proposals, state.currentTab);
  // Try forward first, then backward (forward works for full list,
  // backward is needed when items are removed from a filtered tab)
  for (var i = 0; i < visible.length; i++) {
    if (visible[i] > fromIndex) {
      state.selectedIndex = visible[i];
      renderSidebar();
      renderContent();
      return;
    }
  }
  for (var j = visible.length - 1; j >= 0; j--) {
    state.selectedIndex = visible[j];
    renderSidebar();
    renderContent();
    return;
  }
  state.selectedIndex = null;
  renderSidebar();
  renderContent();
}

// ── Editor ────────────────────────────────────────────────

// Unsaved-edit guard (UI audit H3): the decision helpers are pure — a
// declined confirm leaves the caller's state untouched, so callers must
// place them BEFORE any mutation.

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

// Edit-mode banner (UI audit M16): the #editBanner element in index.html was
// never shown. Toggle its .visible class from every editingField transition
// (startEdit shows it; saveEdit success / cancelEdit hide it). Null-guarded:
// the DOM-stub harness returns null for unknown ids.
function updateEditBanner() {
  var banner = document.getElementById('editBanner');
  if (!banner) return;
  if (state.editingField) banner.classList.add('visible');
  else banner.classList.remove('visible');
}

export function startEdit(field) {
  state.editingField = field;
  // Stable identity for renderContent's editor-preservation check (H3):
  // same 'journal::entity' format as the tree's selected_id.
  var ep = state.selectedIndex !== null ? proposals[state.selectedIndex] : null;
  state.editingKey = ep ? (ep.source_journal || 'Uncategorized') + '::' + ep.entity_name : null;
  renderContent();
  var editor = document.getElementById('synopsisEditor');
  if (editor) {
    state.editingOriginal = editor.value;
    editor.focus();
    editor.selectionStart = editor.value.length;
  }
  updateEditBanner();
}

export async function saveEdit() {
  if (state.selectedIndex === null || !state.editingField) return false;
  var pid = currentProposalId();
  if (!pid) return false; // no server ID to save against (e.g. sync placeholder)
  var editor = document.getElementById('synopsisEditor');
  if (!editor) return false;
  var text = editor.value;
  var fieldKey =
    state.editingField === 'synopsis' ? (proposals[state.selectedIndex].proposal_type === 'new_entity' ? 'draft_entry' : 'proposed_entry') : null;

  if (fieldKey) {
    var result = await apiCall('/api/proposals/' + pid + '/edit', 'POST', { entry: text });
    if (result && result.proposal) {
      // Identity re-validation: the selection may have moved during the POST;
      // only write pane state when the edited proposal is still selected.
      var idx = findProposalIndex(pid);
      if (idx !== -1 && idx === state.selectedIndex) {
        proposals[idx] = result.proposal;
        state.editingField = null;
        renderSidebar();
        renderContent();
        saveTreeState(); // persist state alongside edited proposal
      }
      updateEditBanner(); // M16: reflect editingField (selection moves cancel first, so this hides the banner)
      showToast('Changes saved', 'success');
      return true;
    }
    return false; // apiCall failed (it toasts) or the server returned no proposal
  }
  return false;
}

export function cancelEdit() {
  state.editingField = null;
  state.editingKey = null;
  renderContent();
  updateEditBanner();
}

// ── Relation management ───────────────────────────────────

export async function addRelation() {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  var target = document.getElementById('newRelTarget').value.trim();
  var action = document.getElementById('newRelAction').value;
  var relation = document.getElementById('newRelRelation').value.trim();
  var attitude = document.getElementById('newRelAttitude').value.trim();

  if (!target || !relation) {
    showToast('Target and relation are required', 'error');
    return;
  }

  // Resolve entity ID from datalist for the target name
  var entityId = null;
  var options = document.getElementById('allEntityDatalist').options;
  for (var i = 0; i < options.length; i++) {
    if (options[i].value === target) {
      entityId = options[i].getAttribute('data-entity-id');
      break;
    }
  }

  // Auto-register new types (same logic as saveRelationEdit)
  if (!state.knownRelationTypes.includes(relation)) {
    var createResult = await apiCall('/api/known-relation-types', 'POST', { label: relation });
    if (createResult && createResult.ok) {
      state.knownRelationTypes.push(relation);
      // Rebuild datalist option without full reload
      var dl = document.getElementById('relationTypeDatalist');
      if (dl) {
        var opt = document.createElement('option');
        opt.value = relation; // DOM property assignment — no HTML escaping needed
        dl.appendChild(opt);
      }
    }
  }

  var result = await apiCall('/api/proposals/' + pid + '/relation', 'POST', {
    action: action,
    target_name: target,
    target_entity_id: entityId,
    relation: relation,
    attitude: attitude,
    reason: '',
    owner_name: '',
  });
  if (result && result.proposal) {
    // Identity re-validation: the selection may have moved during the POSTs;
    // only write pane state when the edited proposal is still selected.
    var idx = findProposalIndex(pid);
    if (idx !== -1 && idx === state.selectedIndex) {
      proposals[idx] = result.proposal;
      renderSidebar();
      renderContent();
      saveTreeState(); // persist state alongside added relation
    }
    showToast('Relation added', 'success');
    // Clear form — the pane may have re-rendered mid-flight, so null-guard.
    var clearIds = ['newRelTarget', 'newRelRelation', 'newRelAttitude'];
    for (var ci = 0; ci < clearIds.length; ci++) {
      var cEl = document.getElementById(clearIds[ci]);
      if (cEl) cEl.value = '';
    }
  }
}

export async function deleteRelation(idx) {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  var p = proposals[state.selectedIndex];
  if (!p) {
    showToast('No proposal selected.', 'error');
    return;
  }
  // M13: the pane may render against an older queue snapshot — a
  // loadProposals() refresh between render and click can shrink (or replace)
  // relation_changes, so resolve the row safely instead of dereferencing it.
  var rel = p.relation_changes && p.relation_changes[idx];
  if (!rel) {
    showToast('This relation no longer exists — the queue may have refreshed.', 'error');
    return;
  }
  // M13: destructive and single-click — confirm with the relation row's
  // details (owner -- type --> target) before sending the delete.
  var relOwner = rel.owner_name || p.entity_name;
  if (!confirm('Delete relation "' + relOwner + ' -- ' + rel.relation + ' --> ' + rel.target_name + '"?')) return;
  var result = await apiCall('/api/proposals/' + pid + '/relation', 'POST', {
    action: 'delete',
    target_name: rel.target_name,
  });
  if (result && result.proposal) {
    // Identity re-validation: the selection may have moved during the POST;
    // only write pane state when the edited proposal is still selected.
    var idx = findProposalIndex(pid);
    if (idx !== -1 && idx === state.selectedIndex) {
      proposals[idx] = result.proposal;
      renderSidebar();
      renderContent();
      saveTreeState(); // persist state alongside deleted relation
    }
    showToast('Relation deleted', 'success');
    // Refresh known types in case this was the last use of a type
    loadKnownTypes();
  }
}

// ── Truncation regeneration ───────────────────────────────

export async function regenerateProposal() {
  if (state.selectedIndex === null) return;
  var p = proposals[state.selectedIndex];
  if (!p) {
    showToast('No proposal selected', 'error');
    return;
  }
  if (p.proposal_type !== 'update' && p.proposal_type !== 'new_entity') {
    showToast('Only update and new-entity proposals can be regenerated', 'error');
    return;
  }
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  // H3: regenerating overwrites the pane with fresh LLM output — unsaved
  // edits are discarded, so confirm first (before beginApply/showLoading).
  if (!confirmDiscardEdits('Regenerating will discard your unsaved edits. Continue?')) return;
  if (state.editingField) cancelEdit();

  // In-flight guard: LLM regeneration takes seconds–minutes; the keyboard
  // re-fires g while it runs (shared with the other apply paths).
  if (!beginApply()) return;
  try {
    showLoading('Regenerating proposal...', 'Contacting LLM for fresh output — this may take a moment.');

    var result = await apiCall('/api/proposals/' + pid + '/regenerate', 'POST');
    hideLoading();
    if (!result) return;

    if (result.ok) {
      // Identity re-validation: this is the slowest await of all — by landing
      // time the user may have navigated to another proposal. Only write when
      // the regenerated proposal is still selected.
      var idx = findProposalIndex(pid);
      if (idx !== -1 && idx === state.selectedIndex) {
        proposals[idx] = result.proposal;
        renderSidebar();
        renderContent();
        saveTreeState(); // persist state alongside regenerated proposal
      }
      showToast('Regeneration successful — proposal updated with fresh LLM output.', 'success');
    } else {
      var msg = result.error || 'Regeneration failed';
      showToast(msg, 'error');
    }
  } finally {
    endApply();
  }
}

export function reviewNewProposals() {
  if (!confirmDiscardEdits()) return; // H3: confirm before discarding unsaved edits
  stopElapsedTimer();
  state.currentTab = 'new';
  state.selectedIndex = null;
  renderSidebar();
  var visible = getVisibleIndices(proposals, state.currentTab);
  if (visible.length > 0) {
    state.selectedIndex = visible[0];
  }
  renderContent();
}