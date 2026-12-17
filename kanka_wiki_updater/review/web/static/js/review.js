// review.js — proposal detail pane (renderContent), relation-editor UI,
// diff-view toggle. Placeholder resolution matches by name + resolved journal
// (see tests/test_sync/test_placeholder_bug_fix.py).
// renderContent builds DOM nodes (C3 of the ES-module refactor) — no HTML
// string templates, so there is no escaping surface.
import { apiCall } from './api.js';
import { loadKnownTypes } from './datalists.js';
import { renderSideBySideDiff, renderUnifiedDiff } from './diff.js';
import { hideLoading, showLoading, showToast } from './ui.js';
import { currentProposalId, findProposalIndex, hooks, proposals, state } from './state.js';
import { appendTextWithBreaks, isSafeJournalUrl, makeEl, stripHtml } from './util.js';
import { renderSidebar, saveTreeState } from './tree.js';

// Source-journal link builder (R-N2): only real https:// URLs become anchors
// (blocks javascript:/data: URLs). Returns an <a> element or null; href is
// assigned as a property, so there is no attribute-escaping surface.
function sourceJournalAnchor(url) {
  if (!isSafeJournalUrl(url)) return null;
  var a = makeEl('a');
  a.href = url;
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  return a;
}

// Source line: "← <journal name>" with the name wrapped in an anchor when safe.
function sourceLineDiv(p) {
  var div = makeEl('div', 'source');
  div.appendChild(document.createTextNode('\u2190 '));
  var anchor = sourceJournalAnchor(p._source_journal_url);
  if (anchor) {
    anchor.appendChild(document.createTextNode(p.source_journal));
    div.appendChild(anchor);
  } else {
    div.appendChild(document.createTextNode(p.source_journal || ''));
  }
  return div;
}

// Dedup flag for placeholder resolution: while the /api/proposals fetch is in
// flight, later renderContent() calls (proposal_pushed events re-render per
// event during sync) skip the fetch — the in-flight fetch renders on landing.
var _resolving = false;

// M5 miss card: shown when a resolution fetch finds no matching proposal yet
// (sync still running) or fails, instead of leaving a stale pane.
function renderResolvingCard(entityName) {
  var content = document.getElementById('content');
  var card = makeEl('div', 'empty-state');
  card.appendChild(makeEl('h3', '', 'Resolving proposal...'));
  card.appendChild(document.createTextNode(entityName + ' — waiting for sync to finish.'));
  content.replaceChildren(card);
}

// M19: the diff container's entrance animation (fadeUp) runs on its first
// build only — selection changes and background re-renders rebuild the
// element and would otherwise replay it (flicker on every navigation).
var _firstDiffPaint = false;

export function renderContent() {
  var content = document.getElementById('content');
  if (state.selectedIndex === null || state.selectedIndex >= proposals.length) {
    if (state.currentTab !== 'sync') {
      var empty = makeEl('div', 'empty-state');
      empty.appendChild(makeEl('h3', '', 'No proposal selected'));
      empty.appendChild(document.createTextNode('Select one from the sidebar.'));
      content.replaceChildren(empty);
    } else {
      hooks.renderSyncContent();
    }
    return;
  }

  // Resolve any _sync_placeholder before rendering detail — ensures real data
  // appears immediately on load/insertion instead of a blank placeholder card.
  if (proposals[state.selectedIndex] && proposals[state.selectedIndex]._sync_placeholder) {
    if (_resolving) return; // resolution fetch in flight; it renders on landing
    // Identity is the object reference (placeholders have no proposal_id): a
    // loadProposals() refresh during the fetch replaces array contents, and the
    // landing must not write over whatever moved into the selected slot.
    var ph = proposals[state.selectedIndex];
    var phName = ph.entity_name;
    var placeholderJournal = ph.source_journal;
    _resolving = true;
    showLoading('Resolving proposal...', 'Fetching full data for: ' + phName);

    apiCall('/api/proposals', 'GET')
      .then(function (result) {
        _resolving = false;
        hideLoading();
        var idx = proposals.indexOf(ph);
        if (idx === -1 || idx !== state.selectedIndex) return; // stale landing — the view already reconciled
        if (!result || !Array.isArray(result)) {
          renderResolvingCard(phName);
          return;
        }
        // Determine the real journal for matching (same logic as selectProposal).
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
        // Find the resolved (non-placeholder) proposal matching name + journal.
        for (var ri = 0; ri < result.length; ri++) {
          if (result[ri].entity_name === phName && !result[ri]._sync_placeholder) {
            var matchJournal = result[ri].source_journal || '';
            if (
              (realJournalForMatch && matchJournal === realJournalForMatch) ||
              (!realJournalForMatch && matchJournal === placeholderJournal)
            ) {
              proposals[idx] = result[ri];
              renderContent(); // re-render with full data
              return;
            }
          }
        }
        // Not found yet — the sync may still be running: show the hint card
        // instead of leaving a stale pane.
        renderResolvingCard(phName);
      })
      .catch(function () {
        _resolving = false;
        hideLoading();
        var cIdx = proposals.indexOf(ph);
        if (cIdx !== -1 && cIdx === state.selectedIndex) renderResolvingCard(phName);
      });
    return; // wait for resolution before rendering detail
  }

  var p = proposals[state.selectedIndex];
  var frag = document.createDocumentFragment();

  // ── Header ────────────────────────────────────────────────
  var header = makeEl('div', 'proposal-header');
  var h2 = makeEl('h2');
  if (p.proposal_type === 'new_entity') {
    h2.appendChild(document.createTextNode('New '));
    var typeSpan = makeEl('span', '', p.suggested_type || '');
    typeSpan.style.cssText = 'font-weight:400;color:var(--text-dim);font-size:16px';
    h2.appendChild(typeSpan);
    h2.appendChild(document.createTextNode(': '));
    var nameSpan = makeEl('span');
    nameSpan.id = 'entityNameDisplay';
    appendTextWithBreaks(nameSpan, p.entity_name);
    h2.appendChild(nameSpan);
  } else {
    if (p.status === 'applied') {
      var okIcon = makeEl('span', '', '\u2713');
      okIcon.style.cssText = 'color:var(--green);font-weight:700;';
      h2.appendChild(okIcon);
    } else if (p.status === 'rejected') {
      var noIcon = makeEl('span', '', '\u2717');
      noIcon.style.cssText = 'color:var(--red);font-weight:700;';
      h2.appendChild(noIcon);
    } else {
      h2.appendChild(document.createTextNode('\u25cb'));
    }
    h2.appendChild(document.createTextNode(' '));
    appendTextWithBreaks(h2, p.entity_name);
    h2.appendChild(document.createTextNode(' '));
    var kindSpan = makeEl('span');
    kindSpan.style.cssText = 'font-weight:400;color:var(--text-dim);font-size:16px';
    appendTextWithBreaks(kindSpan, '(' + (p.entity_kind || '') + ')');
    h2.appendChild(kindSpan);
  }
  header.appendChild(h2);
  header.appendChild(sourceLineDiv(p));

  if (p.proposal_type !== 'new_entity' && p.change_summary) {
    var summary = makeEl('div', 'summary');
    appendTextWithBreaks(summary, p.change_summary);
    header.appendChild(summary);
  }
  frag.appendChild(header);

  // Regenerate button for update proposals — sibling of the header div,
  // matching the original layout.
  if (p.proposal_type !== 'new_entity') {
    var regenWrap = makeEl('div');
    regenWrap.style.cssText = 'padding:8px 0';
    var regenProposalBtn = makeEl('button', 'btn', '\u21bb Regenerate Proposal');
    regenProposalBtn.dataset.action = 'regenerate';
    regenProposalBtn.style.cssText = 'font-size:12px;padding:4px 12px;';
    regenWrap.appendChild(regenProposalBtn);
    frag.appendChild(regenWrap);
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
      frag.appendChild(makeEl('div', 'warning critical', '!! ' + dropped.length + ' mention link(s) missing from new version!'));
    }
  }

  // Truncation warning with regenerate button
  var isTruncated = p.truncated === true || (p.change_summary && p.change_summary.indexOf('[TRUNCATED:') !== -1);
  if (isTruncated && p.proposal_type === 'update') {
    var truncWarn = makeEl('div', 'warning');
    truncWarn.id = 'truncationWarning';
    truncWarn.appendChild(
      document.createTextNode(
        '\u26a0 This proposal may be truncated — the LLM hit its token limit and output was cut off. ',
      ),
    );
    var truncBtn = makeEl('button', 'btn', 'Regenerate (higher max_tokens)');
    truncBtn.dataset.action = 'regenerate';
    truncBtn.style.cssText = 'padding:4px 12px;font-size:12px;margin-left:12px;';
    truncWarn.appendChild(truncBtn);
    frag.appendChild(truncWarn);
  } else if (isTruncated && p.proposal_type === 'new_entity') {
    frag.appendChild(
      makeEl(
        'div',
        'warning',
        '\u26a0 This new-entity suggestion may be truncated — the LLM output was cut off. Edit manually to fix.',
      ),
    );
  }

  // Info loss warning: proposed synopsis is much shorter than previous
  var prevLen = (p.previous_entry || '').length;
  var newLen = (p.proposed_entry || '').length;
  if (prevLen > 200 && newLen < 0.65 * prevLen) {
    frag.appendChild(
      makeEl(
        'div',
        'warning critical',
        '\u26a0 WARNING: The proposed synopsis (' +
          newLen +
          ' chars) is much shorter than the previous version (' +
          prevLen +
          ' chars). This likely means old content was summarized/condensed instead of preserved. Review carefully.',
      ),
    );
  }

  // LLM error banner with regenerate button
  if (p._llm_error) {
    var errWarn = makeEl('div', 'warning critical');
    errWarn.id = 'llmErrorWarning';
    errWarn.appendChild(
      document.createTextNode('\u26a0 LLM call failed for this entity. The proposal could not be generated. '),
    );
    var retryBtn = makeEl('button', 'btn', 'Retry (regenerate)');
    retryBtn.dataset.action = 'regenerate';
    retryBtn.style.cssText = 'padding:4px 12px;font-size:12px;margin-left:12px;';
    errWarn.appendChild(retryBtn);
    var errDetail = makeEl('div');
    errDetail.style.cssText =
      'margin-top:8px;padding:8px;background:var(--bg);border-radius:4px;font-family:monospace;font-size:11px;white-space:pre-wrap;word-break:break-word;';
    errDetail.textContent = p._llm_error;
    errWarn.appendChild(errDetail);
    frag.appendChild(errWarn);
  }

  // ── Synopsis / draft editing area ─────────────────────────
  var synopsisHeading = p.proposal_type === 'new_entity' ? 'Draft Synopsis' : 'Synopsis';
  var diffSection = makeEl('div', 'diff-section');
  var h3 = makeEl('h3');
  h3.appendChild(document.createTextNode(synopsisHeading + ' '));
  if (p.proposal_type !== 'new_entity') {
    var isSideBySide = state.diffViewMode === 'side-by-side';
    var toggleBtn = makeEl('button', 'diff-view-toggle', isSideBySide ? '\u262f Unified' : '\u25aa Side-by-Side');
    toggleBtn.dataset.action = 'toggle-diff';
    toggleBtn.title = 'Switch to side-by-side view';
    h3.appendChild(toggleBtn);
  }
  diffSection.appendChild(h3);

  var diffContainer = makeEl('div', 'diff-container' + (_firstDiffPaint ? '' : ' animate-in'));
  _firstDiffPaint = true;
  if (state.editingField === 'synopsis') {
    var currentText = p.proposal_type === 'new_entity' ? p.draft_entry : p.proposed_entry;
    // H3: preserve the live editor value when this re-render is for the SAME
    // proposal (e.g. background SSE proposal_pushed → loadProposals). The key
    // check prevents carrying text across a selection change; the old editor
    // is still in the DOM until the final replaceChildren below.
    var editingKey = (p.source_journal || 'Uncategorized') + '::' + p.entity_name;
    var existingEditor = document.getElementById('synopsisEditor');
    var textarea = makeEl('textarea', 'synopsis-editor');
    textarea.id = 'synopsisEditor';
    textarea.setAttribute('aria-label', 'Synopsis text'); // M23: placeholder-only input needs a label
    textarea.value = existingEditor && state.editingKey === editingKey
      ? existingEditor.value
      : stripHtml(currentText || '');
    diffContainer.appendChild(textarea);
  } else if (p.proposal_type === 'new_entity') {
    var hasDraft = !!(p.draft_entry && p.draft_entry.trim());
    // M23: native button — keyboard-operable edit target. The visible hint
    // stays in the DOM and is referenced via aria-describedby so screen
    // readers announce the draft text plus the edit affordance.
    var draftLine = makeEl('button', 'diff-line');
    draftLine.type = 'button';
    draftLine.style.cssText = 'cursor:pointer;padding:16px;min-height:60px;';
    draftLine.dataset.action = 'edit';
    draftLine.dataset.field = 'synopsis';
    appendTextWithBreaks(draftLine, hasDraft ? p.draft_entry : '(none)');
    diffContainer.appendChild(draftLine);
    if (!hasDraft) {
      var genBtn = makeEl('button', 'btn', '\u21bb Generate Synopsis');
      genBtn.dataset.action = 'regenerate';
      genBtn.style.cssText = 'font-size:11px;padding:4px 12px;margin-top:8px;';
      diffContainer.appendChild(genBtn);
    }
    var clickHint = makeEl('div', '', 'Click to edit');
    clickHint.id = 'draftEditHint';
    clickHint.style.cssText = 'padding:4px 14px;font-size:11px;color:var(--text-dim)';
    diffContainer.appendChild(clickHint);
    draftLine.setAttribute('aria-describedby', 'draftEditHint');
  } else if (state.diffViewMode === 'side-by-side') {
    diffContainer.appendChild(renderSideBySideDiff(p.previous_entry, p.proposed_entry));
  } else {
    diffContainer.appendChild(renderUnifiedDiff(p.previous_entry, p.proposed_entry));
  }
  diffSection.appendChild(diffContainer);
  frag.appendChild(diffSection);

  // ── Relation changes (update proposals only) ──────────────
  if (p.relation_changes && p.relation_changes.length > 0) {
    var relSection = makeEl('div', 'diff-section');
    relSection.appendChild(makeEl('h3', '', 'Relationship Changes'));
    var relList = makeEl('div', 'relations-list');

    for (var rcIdx = 0; rcIdx < p.relation_changes.length; rcIdx++) {
      var rc = p.relation_changes[rcIdx];
      var actionClass = rc.action === 'create' ? 'rel-create' : rc.action === 'update' ? 'rel-update' : 'rel-delete';

      // Each relation change applies to its owner (entity being updated by default,
      // or a different entity for system-generated reciprocals).
      var displayOwner = rc.owner_name || p.entity_name;
      var card = makeEl('div', 'relation-card');
      card.id = 'rel-' + rcIdx;

      var relHeader = makeEl('div', 'rel-header');
      var actionSpan = makeEl('span', 'rel-action ' + actionClass);
      appendTextWithBreaks(actionSpan, rc.action);
      relHeader.appendChild(actionSpan);

      var targetSpan = makeEl('span', 'rel-target');
      appendTextWithBreaks(targetSpan, displayOwner);
      targetSpan.appendChild(document.createTextNode(' --'));
      var typeInput = makeEl('input', 'rel-type-input');
      typeInput.type = 'text';
      typeInput.dataset.index = String(rcIdx);
      typeInput.setAttribute('value', rc.relation || '');
      typeInput.setAttribute('list', 'relationTypeDatalist');
      typeInput.setAttribute('aria-label', 'Relation type for ' + displayOwner); // M23
      targetSpan.appendChild(typeInput);
      if (rc._type_status === 'new_suggested') {
        var newBadge = makeEl('span', 'badge-new-type', 'NEW');
        newBadge.style.cssText = 'margin-left:4px;';
        targetSpan.appendChild(newBadge);
      }
      targetSpan.appendChild(document.createTextNode('--> '));
      var targetInput = makeEl('input', 'rel-target-input');
      targetInput.type = 'text';
      targetInput.dataset.index = String(rcIdx);
      targetInput.setAttribute('value', rc.target_name || '');
      targetInput.setAttribute('list', 'allEntityDatalist');
      targetInput.setAttribute('aria-label', 'Target entity for ' + displayOwner); // M23
      targetSpan.appendChild(targetInput);
      relHeader.appendChild(targetSpan);

      var saveBtn = makeEl('button', 'btn rel-save-btn', 'Save');
      saveBtn.dataset.index = String(rcIdx);
      saveBtn.style.cssText = 'display:none;padding:2px 8px;font-size:11px;';
      relHeader.appendChild(saveBtn);

      var deleteBtn = makeEl('button', 'btn', 'Delete');
      deleteBtn.dataset.action = 'delete-relation';
      deleteBtn.dataset.index = String(rcIdx);
      deleteBtn.style.cssText = 'padding:2px 8px;font-size:11px;margin-left:auto;';
      relHeader.appendChild(deleteBtn);

      card.appendChild(relHeader);

      var attitudeDiv = makeEl('div');
      attitudeDiv.style.cssText = 'font-size:12px;color:var(--text-dim)';
      appendTextWithBreaks(attitudeDiv, 'Attitude: ' + (rc.attitude || 'N/A'));
      card.appendChild(attitudeDiv);

      var reasonDiv = makeEl('div', 'rel-reason');
      appendTextWithBreaks(reasonDiv, 'Reason: ' + (rc.reason || ''));
      card.appendChild(reasonDiv);

      relList.appendChild(card);
    }
    relSection.appendChild(relList);

    // Add new relation form
    var addForm = makeEl('div', 'add-relation-form');
    var newTarget = makeEl('input');
    newTarget.type = 'text';
    newTarget.id = 'newRelTarget';
    newTarget.setAttribute('aria-label', 'Target entity name'); // M23
    newTarget.setAttribute('list', 'allEntityDatalist');
    newTarget.placeholder = 'Target name (select or type)';
    addForm.appendChild(newTarget);
    var newAction = makeEl('select');
    newAction.id = 'newRelAction';
    newAction.setAttribute('aria-label', 'Relation action'); // M23
    var optCreate = makeEl('option', '', 'create');
    optCreate.value = 'create';
    var optUpdate = makeEl('option', '', 'update');
    optUpdate.value = 'update';
    newAction.appendChild(optCreate);
    newAction.appendChild(optUpdate);
    addForm.appendChild(newAction);
    var newRelation = makeEl('input');
    newRelation.type = 'text';
    newRelation.id = 'newRelRelation';
    newRelation.setAttribute('aria-label', 'Relation type'); // M23
    newRelation.setAttribute('list', 'relationTypeDatalist');
    newRelation.placeholder = 'Relation (e.g. ally)';
    addForm.appendChild(newRelation);
    var newAttitude = makeEl('input');
    newAttitude.type = 'text';
    newAttitude.id = 'newRelAttitude';
    newAttitude.setAttribute('aria-label', 'Attitude'); // M23
    newAttitude.placeholder = 'Attitude';
    addForm.appendChild(newAttitude);
    var addBtn = makeEl('button');
    addBtn.dataset.action = 'add-relation';
    addBtn.textContent = 'Add';
    addForm.appendChild(addBtn);
    relSection.appendChild(addForm);

    frag.appendChild(relSection);
  }

  // ── Status indicator ──────────────────────────────────────
  if (p.status !== 'pending') {
    var statusColor = p.status === 'applied' ? 'var(--green)' : 'var(--red)';
    var statusDiv = makeEl('div');
    statusDiv.style.cssText =
      'text-align:center;padding:16px;color:' + statusColor + ';font-weight:600;font-size:14px';
    statusDiv.textContent = 'Status: ' + p.status.toUpperCase();
    frag.appendChild(statusDiv);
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

  content.replaceChildren(frag);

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
    // Identity re-validation: the selection may have moved during the POSTs;
    // only write pane state when the edited proposal is still selected.
    var idx = findProposalIndex(pid);
    if (idx !== -1 && idx === state.selectedIndex) {
      proposals[idx] = result.proposal;
      renderSidebar();
      renderContent();
      saveTreeState(); // persist state alongside updated relation
    }
    showToast('Relation updated', 'success');
  }
}