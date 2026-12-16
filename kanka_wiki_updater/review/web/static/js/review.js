// review.js — proposal detail pane (renderContent), relation-editor UI,
// diff-view toggle. Placeholder resolution matches by name + resolved journal
// (see tests/test_sync/test_placeholder_bug_fix.py).
import { apiCall } from './api.js';
import { loadKnownTypes } from './datalists.js';
import { renderSideBySideDiff, renderUnifiedDiff } from './diff.js';
import { hideLoading, showLoading, showToast } from './ui.js';
import { currentProposalId, hooks, proposals, state } from './state.js';
import { escapeAttr, escapeHtml, escapeJsHtml, isSafeJournalUrl, renderJournalLinks, stripHtml } from './util.js';
import { renderSidebar, saveTreeState } from './tree.js';

// Source-journal link builder (R-N2): only real https:// URLs become anchors
// (blocks javascript:/data: URLs); the attribute value is escaped.
function sourceJournalLink(url) {
  if (!isSafeJournalUrl(url)) return '';
  return '<a href="' + escapeAttr(url) + '" target="_blank" rel="noopener noreferrer">';
}

export function renderContent() {
  var content = document.getElementById('content');
  if (state.selectedIndex === null || state.selectedIndex >= proposals.length) {
    if (state.currentTab !== 'sync') {
      content.innerHTML = '<div class="empty-state"><h3>No proposal selected</h3>Select one from the sidebar.</div>';
    } else {
      hooks.renderSyncContent();
    }
    return;
  }

  // Resolve any _sync_placeholder before rendering detail — ensures real data
  // appears immediately on load/insertion instead of a blank placeholder card.
  if (proposals[state.selectedIndex] && proposals[state.selectedIndex]._sync_placeholder) {
    var selIdx = state.selectedIndex;
    showLoading('Resolving proposal...', 'Fetching full data for: ' + proposals[selIdx].entity_name);

    // Determine the real journal for matching (same logic as selectProposal).
    var placeholderJournal = proposals[selIdx].source_journal;
    var realJournalForMatch = placeholderJournal;
    if (realJournalForMatch === 'Syncing...') {
      for (var sk in state.syncEntities) {
        if (state.syncEntities[sk]._meta) continue;
        if (state.syncEntities[sk].name === proposals[selIdx].entity_name && state.syncEntities[sk].journal_name) {
          realJournalForMatch = state.syncEntities[sk].journal_name;
          break;
        }
      }
    }

    apiCall('/api/proposals', 'GET')
      .then(function (result) {
        hideLoading();
        if (!result || !Array.isArray(result)) return;
        // Find the resolved (non-placeholder) proposal matching name + journal.
        for (var ri = 0; ri < result.length; ri++) {
          if (result[ri].entity_name === proposals[selIdx].entity_name && !result[ri]._sync_placeholder) {
            var matchJournal = result[ri].source_journal || '';
            if (
              (realJournalForMatch && matchJournal === realJournalForMatch) ||
              (!realJournalForMatch && matchJournal === placeholderJournal)
            ) {
              proposals[selIdx] = result[ri];
              renderContent(); // re-render with full data
              return;
            }
          }
        }
      })
      .catch(function () {
        hideLoading();
      });
    return; // wait for resolution before rendering detail
  }

  var p = proposals[state.selectedIndex];
  var html = '';

  // ── Header ────────────────────────────────────────────────
  if (p.proposal_type === 'new_entity') {
    html +=
      '<div class="proposal-header"><h2>New <span style="font-weight:400;color:var(--text-dim);font-size:16px">' +
      escapeJsHtml(p.suggested_type) +
      '</span>: <span id="entityNameDisplay">' +
      escapeJsHtml(p.entity_name) +
      '</span></h2>';
    var sourceLink = sourceJournalLink(p._source_journal_url);
    var sourceClose = sourceLink ? '</a>' : '';
    html += '<div class="source">&#8592; ' + sourceLink + escapeJsHtml(p.source_journal) + sourceClose + '</div></div>';
  } else {
    var statusIcon = { pending: '&#9675;', applied: '<span style="color:var(--green);font-weight:700;">&#10003;</span>', rejected: '<span style="color:var(--red);font-weight:700;">&#10007;</span>' }[p.status] || '&#9675;';
    html +=
      '<div class="proposal-header"><h2>' +
      statusIcon +
      ' ' +
      escapeJsHtml(p.entity_name) +
      ' <span style="font-weight:400;color:var(--text-dim);font-size:16px">(' +
      escapeJsHtml(p.entity_kind) +
      ')</span></h2>';
    var sourceLink = sourceJournalLink(p._source_journal_url);
    var sourceClose = sourceLink ? '</a>' : '';
    html += '<div class="source">&#8592; ' + sourceLink + escapeJsHtml(p.source_journal) + sourceClose + '</div>';
    if (p.change_summary) {
      html += '<div class="summary">' + escapeJsHtml(p.change_summary) + '</div>';
    }
    html += '</div>';

    // Regenerate link for update proposals
    html +=
      '<div style="padding:8px 0">' +
      '<button class="btn" data-action="regenerate" style="font-size:12px;padding:4px 12px;">&#8635; Regenerate Proposal</button></div>';
  }

  // ── Warnings ──────────────────────────────────────────────
  var prevEntry = p.previous_entry || '';
  var proposedEntry = p.proposed_entry || '';
  if (prevEntry && proposedEntry) {
    var oldIds = (prevEntry.match(/\[entity:(\d+)\]/g) || []).map(function (s) {
      return s.match(/(\d+)/)[1];
    });
    var newIds = (proposedEntry.match(/\[entity:(\d+)\]/g) || []).map(function (s) {
      return s.match(/(\d+)/)[1];
    });
    var dropped = oldIds.filter(function (x) {
      return newIds.indexOf(x) === -1;
    });
    if (dropped.length > 0) {
      html += '<div class="warning critical">!! ' + dropped.length + ' mention link(s) missing from new version!</div>';
    }
  }

  // Truncation warning with regenerate button
  var isTruncated = p.truncated === true || (p.change_summary && p.change_summary.indexOf('[TRUNCATED:') !== -1);
  if (isTruncated && p.proposal_type === 'update') {
    html +=
      '<div class="warning" id="truncationWarning">' +
      '&#9888; This proposal may be truncated — the LLM hit its token limit and output was cut off. ' +
      '<button class="btn" data-action="regenerate" style="padding:4px 12px;font-size:12px;margin-left:12px;">Regenerate (higher max_tokens)</button>' +
      '</div>';
  } else if (isTruncated && p.proposal_type === 'new_entity') {
    html += '<div class="warning">&#9888; This new-entity suggestion may be truncated — the LLM output was cut off. Edit manually to fix.</div>';
  }

  // Info loss warning: proposed synopsis is much shorter than previous
  var prevLen = (p.previous_entry || '').length;
  var newLen = (p.proposed_entry || '').length;
  if (prevLen > 200 && newLen < 0.65 * prevLen) {
    html +=
      '<div class="warning critical">&#9888; WARNING: The proposed synopsis (' +
      newLen +
      ' chars) is much shorter than the previous version (' +
      prevLen +
      ' chars). This likely means old content was summarized/condensed instead of preserved. Review carefully.</div>';
  }

  // LLM error banner with regenerate button
  if (p._llm_error) {
    html +=
      '<div class="warning critical" id="llmErrorWarning">' +
      '&#9888; LLM call failed for this entity. The proposal could not be generated. ' +
      '<button class="btn" data-action="regenerate" style="padding:4px 12px;font-size:12px;margin-left:12px;">Retry (regenerate)</button>' +
      '<div style="margin-top:8px;padding:8px;background:var(--bg);border-radius:4px;font-family:monospace;font-size:11px;white-space:pre-wrap;word-break:break-word;">' +
      escapeJsHtml(p._llm_error) +
      '</div>' +
      '</div>';
  }

  // ── Synopsis / draft editing area ─────────────────────────
  var synopsisHeading = p.proposal_type === 'new_entity' ? 'Draft Synopsis' : 'Synopsis';
  var toggleBtn = '';
  if (p.proposal_type !== 'new_entity') {
    var isSideBySide = state.diffViewMode === 'side-by-side';
    toggleBtn =
      '<button class="diff-view-toggle" data-action="toggle-diff" title="Switch to side-by-side view">' +
      (isSideBySide ? '&#9775; Unified' : '&#9642; Side-by-Side') +
      '</button>';
  }
  html += '<div class="diff-section"><h3>' + synopsisHeading + ' ' + toggleBtn + '</h3><div class="diff-container">';
  if (state.editingField === 'synopsis') {
    var currentText = p.proposal_type === 'new_entity' ? p.draft_entry : p.proposed_entry;
    html += '<textarea class="synopsis-editor" id="synopsisEditor">' + escapeHtml(stripHtml(currentText || '')) + '</textarea>';
  } else {
    if (p.proposal_type === 'new_entity') {
      var hasDraft = !!(p.draft_entry && p.draft_entry.trim());
      html +=
        '<div class="diff-line" style="cursor:pointer;padding:16px;min-height:60px;" data-action="edit" data-field="synopsis">' +
        renderJournalLinks(hasDraft ? p.draft_entry : '(none)') +
        '</div>';
      if (!hasDraft) {
        html += '<button class="btn" style="font-size:11px;padding:4px 12px;margin-top:8px;" data-action="regenerate">&#8635; Generate Synopsis</button>';
      }
      html += '<div style="padding:4px 14px;font-size:11px;color:var(--text-dim)">Click to edit</div>';
    } else if (state.diffViewMode === 'side-by-side') {
      html += renderSideBySideDiff(p.previous_entry, p.proposed_entry);
    } else {
      html += renderUnifiedDiff(p.previous_entry, p.proposed_entry);
    }
  }
  html += '</div></div>';

  // ── Relation changes (update proposals only) ──────────────
  if (p.relation_changes && p.relation_changes.length > 0) {
    html += '<div class="diff-section"><h3>Relationship Changes</h3><div class="relations-list">';
    for (var rcIdx = 0; rcIdx < p.relation_changes.length; rcIdx++) {
      var rc = p.relation_changes[rcIdx];
      var actionClass = rc.action === 'create' ? 'rel-create' : rc.action === 'update' ? 'rel-update' : 'rel-delete';
      var relAttrEsc = escapeAttr(rc.relation);
      var targetAttrEsc = escapeAttr(rc.target_name);
      var badgeHtml = '';
      if (rc._type_status === 'new_suggested') {
        badgeHtml = '<span class="badge-new-type" style="margin-left:4px;">NEW</span>';
      }

      // Each relation change applies to its owner (entity being updated by default,
      // or a different entity for system-generated reciprocals).
      var displayOwner = rc.owner_name || p.entity_name;
      html +=
        '<div class="relation-card" id="rel-' +
        rcIdx +
        '">' +
        '<div class="rel-header">' +
        '<span class="rel-action ' +
        actionClass +
        '">' +
        escapeJsHtml(rc.action) +
        '</span>' +
        '<span class="rel-target">' +
        escapeJsHtml(displayOwner) +
        ' --' +
        '<input type="text" class="rel-type-input" data-index="' +
        rcIdx +
        '" value="' +
        relAttrEsc +
        '" list="relationTypeDatalist">' +
        badgeHtml +
        '--> <input type="text" class="rel-target-input" data-index="' +
        rcIdx +
        '" value="' +
        targetAttrEsc +
        '" list="allEntityDatalist">' +
        '</span>' +
        '<button class="btn rel-save-btn" data-index="' +
        rcIdx +
        '" style="display:none;padding:2px 8px;font-size:11px;">Save</button>' +
        '<button class="btn" data-action="delete-relation" data-index="' +
        rcIdx +
        '" style="padding:2px 8px;font-size:11px;margin-left:auto;">Delete</button>' +
        '</div>' +
        '<div style="font-size:12px;color:var(--text-dim)">Attitude: ' +
        escapeJsHtml(rc.attitude || 'N/A') +
        '</div>' +
        '<div class="rel-reason">Reason: ' +
        escapeJsHtml(rc.reason) +
        '</div></div>';
    }
    html += '</div>';

    // Add new relation form
    html +=
      '<div class="add-relation-form">' +
      '<input type="text" id="newRelTarget" list="allEntityDatalist" placeholder="Target name (select or type)">' +
      '<select id="newRelAction"><option value="create">create</option><option value="update">update</option></select>' +
      '<input type="text" id="newRelRelation" list="relationTypeDatalist" placeholder="Relation (e.g. ally)">' +
      '<input type="text" id="newRelAttitude" placeholder="Attitude">' +
      '<button data-action="add-relation">Add</button></div>';
    html += '</div>';
  }

  // ── Status indicator ──────────────────────────────────────
  if (p.status !== 'pending') {
    var statusColor = p.status === 'applied' ? 'var(--green)' : 'var(--red)';
    html +=
      '<div style="text-align:center;padding:16px;color:' +
      statusColor +
      ';font-weight:600;font-size:14px">Status: ' +
      p.status.toUpperCase() +
      '</div>';
  }

  // Show/hide regenerate button for update proposals
  var regenBtn = document.getElementById('regenerateBtn');
  if (regenBtn) {
    regenBtn.style.display = p.proposal_type === 'update' ? '' : 'none';
  }

  // Disable Approve / Synopsis Only for LLM-error stubs whose synopsis was
  // never generated — applying one would wipe the live entry on Kanka.
  // Defense in depth: the server-side apply guard rejects them regardless
  // (keyboard shortcuts included).
  var isErrStub = p.proposal_type === 'update' && p._llm_error && !(p.proposed_entry || '').trim();
  ['approveBtn', 'approveSynopsisBtn'].forEach(function (id) {
    var btn = document.getElementById(id);
    if (!btn) return;
    btn.disabled = isErrStub;
    btn.title = isErrStub ? 'Synopsis was never generated \u2014 regenerate or edit it first' : '';
  });

  content.innerHTML = html;

  // ── Wire up relation type inputs (show Save on change) ───
  var relInputs = content.querySelectorAll('.rel-type-input');
  for (var i = 0; i < relInputs.length; i++) {
    (function (input) {
      var card = input.closest('.relation-card');
      var saveBtn = card.querySelector('.rel-save-btn');
      var targetInput = card.querySelector('.rel-target-input');

      function checkChanges() {
        var origValue = input.defaultValue;
        var currentVal = input.value.trim();
        var isNewType = currentVal && !state.knownRelationTypes.includes(currentVal);
        var hasChanges = currentVal !== origValue || isNewType;

        // Also check target changes
        if (targetInput) {
          var origTarget = targetInput.defaultValue;
          var curTarget = targetInput.value.trim();
          hasChanges = hasChanges || curTarget !== origTarget;
        }

        saveBtn.style.display = hasChanges ? '' : 'none';
      }

      input.addEventListener('input', checkChanges);
      if (targetInput) {
        targetInput.addEventListener('input', checkChanges);
      }

      saveBtn.addEventListener('click', function () {
        saveRelationEdit(parseInt(input.dataset.index, 10));
      });
    })(relInputs[i]);
  }
}

export function toggleDiffView() {
  if (state.editingField) return;
  state.diffViewMode = state.diffViewMode === 'unified' ? 'side-by-side' : 'unified';
  renderContent();
}

// ── Relation editing (inline Save on the relation cards) ───

async function saveRelationEdit(idx) {
  if (state.selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) {
    showToast('No proposal selected.', 'error');
    return;
  }
  var p = proposals[state.selectedIndex];
  var rc = p.relation_changes[idx];

  // Read the edited value from the inline input
  var input = document.querySelector('.rel-type-input[data-index="' + idx + '"]');
  var newRelation = (input ? input.value : '').trim();

  if (!newRelation) {
    showToast('Relation type is required', 'error');
    return;
  }

  // If this is a new type, register it first
  if (!state.knownRelationTypes.includes(newRelation)) {
    var createResult = await apiCall('/api/known-relation-types', 'POST', { label: newRelation });
    if (!createResult || !createResult.ok) {
      showToast('Failed to create relation type "' + newRelation + '"', 'error');
      return;
    }
    // Refresh known types so the datalist updates immediately
    await loadKnownTypes();
  }

  // Read target input and resolve entity ID from datalist
  var relTargetInput = document.querySelector('.rel-target-input[data-index="' + idx + '"]');
  var newTargetName = relTargetInput ? relTargetInput.value.trim() : rc.target_name;

  // Get entity ID from selected datalist option
  var entityId = null;
  if (relTargetInput && relTargetInput.value) {
    var options = document.getElementById('allEntityDatalist').options;
    for (var i = 0; i < options.length; i++) {
      if (options[i].value === relTargetInput.value.trim()) {
        entityId = options[i].getAttribute('data-entity-id');
        break;
      }
    }
  }

  // Send update to backend (action='update' overwrites relation field)
  var result = await apiCall('/api/proposals/' + pid + '/relation', 'POST', {
    action: 'update',
    target_name: newTargetName,
    target_entity_id: entityId,
    relation: newRelation,
    attitude: rc.attitude || '',
    reason: rc.reason || '',
    owner_name: rc.owner_name || '', // preserve for reciprocals
  });

  if (result && result.proposal) {
    proposals[state.selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState(); // persist state alongside updated relation
    showToast('Relation updated', 'success');
  }
}