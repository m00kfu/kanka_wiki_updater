// actions.js — proposal actions: approve/reject/regenerate, edit mode,
// relations, selection, navigation. Placeholder resolution matches by
// name + resolved journal (see tests/test_sync/test_placeholder_bug_fix.py).
import { apiCall } from './api.js';
import { loadKnownTypes } from './datalists.js';
import { renderContent } from './review.js';
import { stopElapsedTimer } from './sync.js';
import { currentProposalId, getCurrentExpanded, getVisibleIndices, hooks, proposals, state } from './state.js';
import { renderSidebar, saveTreeState } from './tree.js';
import { hideLoading, showLoading, showToast } from './ui.js';

var _batchApproving = false; // guard: one journal batch-approve at a time

export async function selectProposal(i) {
  // Resolve sync-placeholder proposals by fetching full data from server
  if (proposals[i] && proposals[i]._sync_placeholder) {
    showLoading('Resolving proposal...', 'Fetching full data for: ' + proposals[i].entity_name);

    var result = await apiCall('/api/proposals', 'GET');
    hideLoading();
    if (!result) return;

    // Determine the real journal for matching:
    // 1. If already resolved (not 'Syncing...'), use it directly.
    // 2. Otherwise, look up via syncEntities (entity_progress events).
    var placeholderJournal = proposals[i].source_journal;
    var realJournalForMatch = placeholderJournal;
    if (realJournalForMatch === 'Syncing...') {
      for (var sk in state.syncEntities) {
        if (state.syncEntities[sk]._meta) continue;
        if (state.syncEntities[sk].name === proposals[i].entity_name && state.syncEntities[sk].journal_name) {
          realJournalForMatch = state.syncEntities[sk].journal_name;
          break;
        }
      }
    }

    // Find the resolved proposal in the server response, matching name + journal.
    for (var j = 0; j < result.length; j++) {
      if (result[j].entity_name === proposals[i].entity_name && !result[j]._sync_placeholder) {
        var matchJournal = result[j].source_journal || '';
        // Match by the resolved real journal when possible.
        if (
          (realJournalForMatch && matchJournal === realJournalForMatch) ||
          (!realJournalForMatch && matchJournal === placeholderJournal)
        ) {
          proposals[i] = result[j];
          state.selectedIndex = i;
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
    state.selectedIndex = i;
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
  if (state.editingField) await saveEdit();
  var oldIndex = state.selectedIndex;
  showLoading('Approving proposal...', 'This may take a moment while changes are synced to Kanka.');
  apiCall('/api/proposals/' + pid + '/status', 'POST', { status: 'approved_all' })
    .then(async function (data) {
      hideLoading();
      if (!data) return;
      proposals[state.selectedIndex] = data.proposal;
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
}

// Batch-approve every pending proposal of one journal, applied sequentially
// through the existing per-proposal status endpoint (same trusted apply path
// as the per-proposal Approve button, incl. revert logging).
export async function batchApproveJournal(journalName) {
  if (_batchApproving) return;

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

  _batchApproving = true;
  showLoading('Approving 0/' + total, journalName);
  var textEl = document.getElementById('loadingText');
  var detailEl = document.getElementById('loadingDetail');
  var okCount = 0;
  var failed = [];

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
    _batchApproving = false;
    hideLoading();
  }

  hooks.loadProposals(); // refresh queue + tree-state and re-render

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
  if (state.editingField) await saveEdit();
  var oldIndex = state.selectedIndex;
  showLoading('Syncing synopsis to Kanka...', 'Updating the wiki entry.');
  apiCall('/api/proposals/' + pid + '/status', 'POST', { status: 'approved_synopsis_only' })
    .then(async function (data) {
      hideLoading();
      if (!data) return;
      proposals[state.selectedIndex] = data.proposal;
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
}

export async function rejectCurrent() {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  var oldIndex = state.selectedIndex;
  if (state.editingField) await saveEdit();
  apiCall('/api/proposals/' + pid + '/status', 'POST', { status: 'rejected' })
    .then(async function (data) {
      hideLoading();
      if (!data) return;
      proposals[state.selectedIndex] = data.proposal;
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
      showToast('Rejected', 'error');
    });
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

export function startEdit(field) {
  state.editingField = field;
  renderContent();
  var editor = document.getElementById('synopsisEditor');
  if (editor) {
    state.editingOriginal = editor.value;
    editor.focus();
    editor.selectionStart = editor.value.length;
  }
}

export async function saveEdit() {
  if (state.selectedIndex === null || !state.editingField) return;
  var pid = currentProposalId();
  if (!pid) return; // no server ID to save against (e.g. sync placeholder)
  var editor = document.getElementById('synopsisEditor');
  var text = editor.value;
  var fieldKey =
    state.editingField === 'synopsis' ? (proposals[state.selectedIndex].proposal_type === 'new_entity' ? 'draft_entry' : 'proposed_entry') : null;

  if (fieldKey) {
    var result = await apiCall('/api/proposals/' + pid + '/edit', 'POST', { entry: text });
    if (result && result.proposal) {
      proposals[state.selectedIndex] = result.proposal;
      state.editingField = null;
      renderSidebar();
      renderContent();
      saveTreeState(); // persist state alongside edited proposal
      showToast('Changes saved', 'success');
    }
  }
}

export function cancelEdit() {
  state.editingField = null;
  renderContent();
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
    proposals[state.selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState(); // persist state alongside added relation
    showToast('Relation added', 'success');
    // Clear form
    document.getElementById('newRelTarget').value = '';
    document.getElementById('newRelRelation').value = '';
    document.getElementById('newRelAttitude').value = '';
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
  var rel = p.relation_changes[idx];
  var result = await apiCall('/api/proposals/' + pid + '/relation', 'POST', {
    action: 'delete',
    target_name: rel.target_name,
  });
  if (result && result.proposal) {
    proposals[state.selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState(); // persist state alongside deleted relation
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

  showLoading('Regenerating proposal...', 'Contacting LLM for fresh output — this may take a moment.');

  var result = await apiCall('/api/proposals/' + pid + '/regenerate', 'POST');
  hideLoading();
  if (!result) return;

  if (result.ok) {
    proposals[state.selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState(); // persist state alongside regenerated proposal
    showToast('Regeneration successful — proposal updated with fresh LLM output.', 'success');
  } else {
    var msg = result.error || 'Regeneration failed';
    showToast(msg, 'error');
  }
}

export function reviewNewProposals() {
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