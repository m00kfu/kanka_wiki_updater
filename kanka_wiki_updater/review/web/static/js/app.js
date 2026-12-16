let selectedIndex = null;
let currentTab = 'new'; // default tab
var appliedJournals = null; // cache for /api/revert/journals (Sync tab)
var skippedEntities = null; // cache for /api/sync/entity-results?status=skipped (Sync tab)
let treeState = { per_tab: {} }; // per-tab expand + last selection (stable ID)
var saveTreeTimeout = null;
var treeStateVersion = 0; // bumped by loadProposals to prevent stale saveTreeState writes
let editingField = null; // 'synopsis' or 'name' for new entities
let editingOriginal = ''; // original text when entering edit mode (for escape-to-cancel)
let diffViewMode = 'unified'; // or 'side-by-side'
let currentSyncJob = null; // {job_id, status}
let syncEventSource = null; // EventSource reference for proper cleanup
let _syncEnded = false;     // guard: prevent auto-reconnect after 'end' event
let _syncReconnects = 0;    // consecutive idle-timeout reconnects without live events
let _retryReconnects = 0;   // same guard for the journal-retry stream
let retryEventSource = null; // EventSource for journal retry SSE
var _batchApproving = false; // guard: one journal batch-approve at a time

// ── Relation type autocomplete state ───────────────────────
var knownRelationTypes = [];   // global cache for autocomplete
var similarTypesSet = new Set(); // union of all similar_types from enrichment

(function initDatalist() {
  var dl = document.createElement('datalist');
  dl.id = 'relationTypeDatalist';
  document.body.appendChild(dl);

  // Entity datalists — one per type + combined
  var types = ['characters', 'locations', 'organisations', 'creatures'];
  types.forEach(function(t) {
    var eDL = document.createElement('datalist');
    eDL.id = t + 'EntityDatalist';
    document.body.appendChild(eDL);
  });
  var allDL = document.createElement('datalist');
  allDL.id = 'allEntityDatalist';
  document.body.appendChild(allDL);
})();

function populateTypeDatalist(types, allSimilar) {
  var dl = document.getElementById('relationTypeDatalist');
  if (!dl) return;
  knownRelationTypes = types || [];
  similarTypesSet = new Set();
  (allSimilar || []).forEach(function(s) { if (s) similarTypesSet.add(s); });

  var seen = {};
  dl.innerHTML = '';
  knownRelationTypes.forEach(function(t) {
    dl.appendChild(makeOption(t));
    seen[t] = true;
  });
  similarTypesSet.forEach(function(s) {
    if (!seen[s]) { dl.appendChild(makeOption(s)); seen[s] = true; }
  });
}

function makeOption(value) {
  var opt = document.createElement('option');
  opt.value = value;  // DOM property assignment — no HTML escaping needed
  return opt;
}

async function loadKnownTypes() {
  try {
    var result = await apiCall('/api/known-relation-types', 'GET');
    if (result) {
      populateTypeDatalist(result.types || [], result.similar_types || []);
    }
  } catch(e) {
    /* empty datalist is fine — no race condition */
  }
}

function populateEntityDatalists(entities) {
  var dl = document.getElementById('allEntityDatalist');
  if (!dl) return;
  dl.innerHTML = '';
  entities.forEach(function(e) {
    var opt = document.createElement('option');
    opt.value = e.name;  // DOM property assignment — no HTML escaping needed
    opt.setAttribute('data-entity-id', e.id);
    dl.appendChild(opt);
  });
}

function loadEntities() {
  try {
    apiCall('/api/entities', 'GET').then(function(result) {
      if (result && result.entities) {
        populateEntityDatalists(result.entities);
      }
    }).catch(function() { /* silent fail — plain text input still works */ });
  } catch(e) { /* ignore */ }
}

// ── Sync progress state (live entity tracking) ─────────────────────────────
let syncEntities = {};   // key: "journal_name::entity_name" → {name, journal_name, status, error_message}
let syncJournalOrder = []; // ordered array of journal names for rendering group order

function getPending() { return proposals.filter(p => p.status === 'pending'); }

function getVisibleIndices() {
  if (currentTab === 'new') {
    return proposals.reduce((acc, p, i) => { if (p.status === 'pending') acc.push(i); return acc; }, []);
  } else {
    return proposals.reduce((acc, p, i) => { if (p.status !== 'pending') acc.push(i); return acc; }, []);
  }
}

// ── Tree state helpers ───────────────────────────────────

function getCurrentExpanded() {
  var pt = treeState.per_tab[currentTab];
  return pt && Array.isArray(pt.expanded) ? pt.expanded : [];
}

function getCurrentSelectedId() {
  var pt = treeState.per_tab[currentTab];
  return pt ? pt.selected_id : null;
}

function saveTreeState() {
  if (saveTreeTimeout) clearTimeout(saveTreeTimeout);
  var snapshotVersion = treeStateVersion; // capture current version
  saveTreeTimeout = setTimeout(function() {
    // Skip the POST if loadProposals() refetched since this timer was scheduled.
    // A stale write could overwrite the new selection with a pre-replacement id.
    if (treeStateVersion !== snapshotVersion) return;
    apiCall('/api/tree-state', 'POST', {
      per_tab: { [currentTab]: { expanded: getCurrentExpanded(), selected_id: getCurrentSelectedId() } }
    }).catch(function() {});
  }, 500);
}

function applyDefaultExpandState() {
  var expanded = getCurrentExpanded();
  if (currentTab === 'new') {
    // Always ensure every journal with a pending proposal is expanded in the NEW tab.
    // This covers both first-load seeding and re-application on tab switches,
    // guaranteeing newly added journal trees begin expanded regardless of which
    // tab you were on when they arrived (via SSE or initial load).
    var visibleIndices = getVisibleIndices();
    for (var i = 0; i < visibleIndices.length; i++) {
      var jName = proposals[visibleIndices[i]].source_journal || 'Uncategorized';
      if (expanded.indexOf(jName) === -1) {
        expanded.push(jName);
      }
    }
  }
  // reviewed and sync: stay collapsed — do nothing
}

function getJournalGroups(visibleIndices) {
  var groups = {};
  var order = [];
  for (var i = 0; i < visibleIndices.length; i++) {
    var idx = visibleIndices[i];
    var p = proposals[idx];
    var key = p.source_journal || 'Uncategorized';
    if (!groups[key]) { groups[key] = []; order.push(key); }
    groups[key].push(idx);
  }
  return { groups: groups, order: order };
}

function toggleJournalGroup(journalName) {
  var expanded = getCurrentExpanded();
  var idx = expanded.indexOf(journalName);
  if (idx === -1) {
    expanded.push(journalName);
  } else {
    expanded.splice(idx, 1);
  }
  saveTreeState();
  renderSidebar();
}

function updateStats() {
  const pending = getPending();
  const applied = proposals.filter(p => p.status === 'applied').length;
  const rejected = proposals.filter(p => p.status === 'rejected').length;
  document.getElementById('stats').textContent = pending.length + ' pending | ' + applied + ' approved | ' + rejected + ' rejected';
  const total = proposals.length;
  const done = applied + rejected;
  const pct = total ? (done / total * 100) : 0;
  document.getElementById('progressFill').style.width = pct + '%';
}

function renderSidebar() {
  var sidebar = document.getElementById('sidebar');
  var html = '<div class="tab-bar" id="tabBar">' +
    '<button class="tab-btn ' + (currentTab === "new" ? "active" : "inactive") + '" data-tab="new" data-action="switch-tab">New</button>' +
    '<button class="tab-btn ' + (currentTab === "reviewed" ? "active" : "inactive") + '" data-tab="reviewed" data-action="switch-tab">Reviewed</button>' +
    '<button class="tab-btn ' + (currentTab === "sync" ? "active" : "inactive") + '" data-tab="sync" data-action="switch-tab">Sync</button>' +
    '</div>';
  html += '<div class="sidebar-list">';

  var pending = proposals.filter(function(p) { return p.status === 'pending'; });
  if (currentTab === 'new') {
    // New entities first, then updates — preserve insertion order within each group
    pending.sort(function(a, b) {
      var aNew = a.proposal_type === 'new_entity' ? 0 : 1;
      var bNew = b.proposal_type === 'new_entity' ? 0 : 1;
      return aNew - bNew;
    });
  }

  var filtered = currentTab === 'new' ? pending : proposals.filter(function(p) { return p.status !== 'pending'; });

  // Build visible indices from filtered list (preserving original array positions)
  var visibleIndices = [];
  for (var fi = 0; fi < filtered.length; fi++) {
    visibleIndices.push(proposals.indexOf(filtered[fi]));
  }

  // Group by journal
  var grouped = getJournalGroups(visibleIndices);
  var currentExpanded = getCurrentExpanded();

  for (var gi = 0; gi < grouped.order.length; gi++) {
    var jName = grouped.order[gi];
    var childIndices = grouped.groups[jName];
    var isExpanded = currentExpanded.indexOf(jName) !== -1;
    var collapseClass = isExpanded ? '' : ' collapsed';

    var pendingCount = 0;
    for (var bpi = 0; bpi < childIndices.length; bpi++) {
      var bp = proposals[childIndices[bpi]];
      if (bp && bp.status === 'pending' && !bp._sync_placeholder) pendingCount++;
    }

    html += '<div class="tree-journal-group' + collapseClass + '">';
    html += '<div class="tree-journal-header" data-action="toggle-journal" data-journal="' + escapeAttr(jName) + '">';
    html += '<span class="group-toggle">' + (isExpanded ? '&#9660;' : '&#9654;') + '</span>';
    html += '<span class="group-name">' + escapeJsHtml(jName) + '</span>';
    if (currentTab === 'new' && pendingCount > 0) {
      html += '<button class="btn btn-batch-approve" data-action="batch-approve" data-journal="' + escapeAttr(jName) + '" title="Approve all pending proposals for this journal">&#10003; Approve all (' + pendingCount + ')</button>';
    }
    html += '<span class="group-count">(' + childIndices.length + ')</span>';
    html += '</div>';

    // Child proposals — only rendered when expanded
    if (isExpanded) {
      html += '<ul class="journal-children">';
      for (var ci = 0; ci < childIndices.length; ci++) {
        var cIdx = childIndices[ci];
        var p = proposals[cIdx];
        var isActive = (cIdx === selectedIndex) ? ' active' : '';
        var kind = p.proposal_type === 'new_entity' ? 'NEW' : 'UPD';
        var badgeClass = p.proposal_type === 'new_entity' ? 'badge-new' : 'badge-upd';
        var statusBadge = '';
        if (p.status === 'applied') { statusBadge = '<span style="color:var(--green);font-weight:700;">&#10003;</span>'; }
        else if (p.status === 'rejected') { statusBadge = '<span style="color:var(--red);font-weight:700;">&#10007;</span>'; }
        var placeholderClass = p._sync_placeholder ? ' sync-placeholder' : '';

        html += '<li class="proposal-item' + isActive + placeholderClass + '" data-action="select-proposal" data-index="' + cIdx + '">' +
          '<div class="name"><span class="badge ' + badgeClass + '">' + kind + '</span>' + escapeJsHtml(p.entity_name) + statusBadge + '</div>' +
          '<div class="meta">' + escapeJsHtml(p.proposal_type === 'new_entity' ? p.suggested_type : p.entity_kind || '') + '</div></li>';
      }
      html += '</ul>';
    }

    html += '</div>'; // close tree-journal-group
  }

  if (visibleIndices.length === 0) {
    html += '<div class="empty-state" style="padding:40px 16px;text-align:center;color:var(--text-dim);">No proposals in this tab.</div>';
  }

  html += '</div>'; // close sidebar-list
  sidebar.innerHTML = html;
}

function switchTab(tab) {
  if (tab === currentTab) return;
  if (editingField) cancelEdit();
  // Save current tab's selection before switching
  saveTreeState();
  currentTab = tab;
  selectedIndex = null;
  if (tab === 'sync') { loadAppliedJournals(); loadSkippedEntities(); }
  if (!treeState.per_tab[currentTab]) {
    treeState.per_tab[currentTab] = { expanded: [], selected_id: null };
  }
  treeState.per_tab[currentTab].selected_id = null;  // clear for new tab
  applyDefaultExpandState();
  renderSidebar();
  renderContent();
}

function renderContent() {
  var content = document.getElementById('content');
  if (selectedIndex === null || selectedIndex >= proposals.length) {
    if (currentTab !== 'sync') {
      content.innerHTML = '<div class="empty-state"><h3>No proposal selected</h3>Select one from the sidebar.</div>';
    } else {
      _renderSyncContent();
    }
    return;
  }

  // Resolve any _sync_placeholder before rendering detail — ensures real data
  // appears immediately on load/insertion instead of a blank placeholder card.
  if (proposals[selectedIndex] && proposals[selectedIndex]._sync_placeholder) {
    var selIdx = selectedIndex;
    showLoading('Resolving proposal...', 'Fetching full data for: ' + proposals[selIdx].entity_name);

    // Determine the real journal for matching (same logic as selectProposal).
    var placeholderJournal = proposals[selIdx].source_journal;
    var realJournalForMatch = placeholderJournal;
    if (realJournalForMatch === 'Syncing...') {
      for (var sk in syncEntities) {
        if (syncEntities[sk]._meta) continue;
        if (syncEntities[sk].name === proposals[selIdx].entity_name && syncEntities[sk].journal_name) {
          realJournalForMatch = syncEntities[sk].journal_name;
          break;
        }
      }
    }

    apiCall('/api/proposals', 'GET').then(function(result) {
      hideLoading();
      if (!result || !Array.isArray(result)) return;
      // Find the resolved (non-placeholder) proposal matching name + journal.
      for (var ri = 0; ri < result.length; ri++) {
        if (result[ri].entity_name === proposals[selIdx].entity_name &&
            !result[ri]._sync_placeholder) {
          var matchJournal = result[ri].source_journal || '';
          if ((realJournalForMatch && matchJournal === realJournalForMatch) ||
              (!realJournalForMatch && matchJournal === placeholderJournal)) {
            proposals[selIdx] = result[ri];
            renderContent(); // re-render with full data
            return;
          }
        }
      }
    }).catch(function() { hideLoading(); });
    return; // wait for resolution before rendering detail
  }

  var p = proposals[selectedIndex];
  var html = '';

  // ── Header ────────────────────────────────────────────────
  if (p.proposal_type === 'new_entity') {
    html += '<div class="proposal-header"><h2>New <span style="font-weight:400;color:var(--text-dim);font-size:16px">' + escapeJsHtml(p.suggested_type) + '</span>: <span id="entityNameDisplay">' + escapeJsHtml(p.entity_name) + '</span></h2>';
    var sourceLink = sourceJournalLink(p._source_journal_url);
    var sourceClose = sourceLink ? '</a>' : '';
    html += '<div class="source">&#8592; ' + sourceLink + escapeJsHtml(p.source_journal) + sourceClose + '</div></div>';
  } else {
    var statusIcon = {'pending':'&#9675;', 'applied':'<span style="color:var(--green);font-weight:700;">&#10003;</span>', 'rejected':'<span style="color:var(--red);font-weight:700;">&#10007;</span>'}[p.status] || '&#9675;';
    html += '<div class="proposal-header"><h2>' + statusIcon + ' ' + escapeJsHtml(p.entity_name) + ' <span style="font-weight:400;color:var(--text-dim);font-size:16px">(' + escapeJsHtml(p.entity_kind) + ')</span></h2>';
    var sourceLink = sourceJournalLink(p._source_journal_url);
    var sourceClose = sourceLink ? '</a>' : '';
    html += '<div class="source">&#8592; ' + sourceLink + escapeJsHtml(p.source_journal) + sourceClose + '</div>';
    if (p.change_summary) { html += '<div class="summary">' + escapeJsHtml(p.change_summary) + '</div>'; }
    html += '</div>';

    // Regenerate link for update proposals
    html += '<div style="padding:8px 0">' +
      '<button class="btn" data-action="regenerate" style="font-size:12px;padding:4px 12px;">&#8635; Regenerate Proposal</button></div>';
  }

  // ── Warnings ──────────────────────────────────────────────
  var prevEntry = p.previous_entry || '';
  var proposedEntry = p.proposed_entry || '';
  if (prevEntry && proposedEntry) {
    var oldIds = (prevEntry.match(/\[entity:(\d+)\]/g) || []).map(function(s){ return s.match(/(\d+)/)[1]; });
    var newIds = (proposedEntry.match(/\[entity:(\d+)\]/g) || []).map(function(s){ return s.match(/(\d+)/)[1]; });
    var dropped = oldIds.filter(function(x){ return newIds.indexOf(x) === -1; });
    if (dropped.length > 0) {
      html += '<div class="warning critical">!! ' + dropped.length + ' mention link(s) missing from new version!</div>';
    }
  }

  // Truncation warning with regenerate button
  var isTruncated = p.truncated === true || (p.change_summary && p.change_summary.indexOf('[TRUNCATED:') !== -1);
  if (isTruncated && p.proposal_type === 'update') {
    html += '<div class="warning" id="truncationWarning">' +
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
    html += '<div class="warning critical">&#9888; WARNING: The proposed synopsis (' + newLen + ' chars) is much shorter than the previous version (' + prevLen + ' chars). This likely means old content was summarized/condensed instead of preserved. Review carefully.</div>';
  }

  // LLM error banner with regenerate button
  if (p._llm_error) {
    html += '<div class="warning critical" id="llmErrorWarning">' +
      '&#9888; LLM call failed for this entity. The proposal could not be generated. ' +
      '<button class="btn" data-action="regenerate" style="padding:4px 12px;font-size:12px;margin-left:12px;">Retry (regenerate)</button>' +
      '<div style="margin-top:8px;padding:8px;background:var(--bg);border-radius:4px;font-family:monospace;font-size:11px;white-space:pre-wrap;word-break:break-word;">' + escapeJsHtml(p._llm_error) + '</div>' +
      '</div>';
  }

  // ── Synopsis / draft editing area ─────────────────────────
  var synopsisHeading = p.proposal_type === 'new_entity' ? 'Draft Synopsis' : 'Synopsis';
  var toggleBtn = '';
  if (p.proposal_type !== 'new_entity') {
    var isSideBySide = diffViewMode === 'side-by-side';
    toggleBtn = '<button class="diff-view-toggle" data-action="toggle-diff" title="Switch to side-by-side view">' +
      (isSideBySide ? '&#9775; Unified' : '&#9642; Side-by-Side') + '</button>';
  }
  html += '<div class="diff-section"><h3>' + synopsisHeading + ' ' + toggleBtn + '</h3><div class="diff-container">';
  if (editingField === 'synopsis') {
    var currentText = p.proposal_type === 'new_entity' ? p.draft_entry : p.proposed_entry;
    html += '<textarea class="synopsis-editor" id="synopsisEditor">' + escapeHtml(stripHtml(currentText || '')) + '</textarea>';
  } else {
    if (p.proposal_type === 'new_entity') {
      var hasDraft = !!(p.draft_entry && p.draft_entry.trim());
      html += '<div class="diff-line" style="cursor:pointer;padding:16px;min-height:60px;" data-action="edit" data-field="synopsis">' + renderJournalLinks(hasDraft ? p.draft_entry : '(none)') + '</div>';
      if (!hasDraft) {
        html += '<button class="btn" style="font-size:11px;padding:4px 12px;margin-top:8px;" data-action="regenerate">&#8635; Generate Synopsis</button>';
      }
      html += '<div style="padding:4px 14px;font-size:11px;color:var(--text-dim)">Click to edit</div>';
    } else if (diffViewMode === 'side-by-side') {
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
      html += '<div class="relation-card" id="rel-' + rcIdx + '">' +
        '<div class="rel-header">' +
          '<span class="rel-action ' + actionClass + '">' + escapeJsHtml(rc.action) + '</span>' +
          '<span class="rel-target">' +
            escapeJsHtml(displayOwner) + ' --' +
            '<input type="text" class="rel-type-input" data-index="' + rcIdx + '" value="' + relAttrEsc + '" list="relationTypeDatalist">' +
            badgeHtml +
            '--> <input type="text" class="rel-target-input" data-index="' + rcIdx + '" value="' + targetAttrEsc + '" list="allEntityDatalist">' +
          '</span>' +
          '<button class="btn rel-save-btn" data-index="' + rcIdx + '" style="display:none;padding:2px 8px;font-size:11px;">Save</button>' +
          '<button class="btn" data-action="delete-relation" data-index="' + rcIdx + '" style="padding:2px 8px;font-size:11px;margin-left:auto;">Delete</button>' +
        '</div>' +
        '<div style="font-size:12px;color:var(--text-dim)">Attitude: ' + escapeJsHtml(rc.attitude || 'N/A') + '</div>' +
        '<div class="rel-reason">Reason: ' + escapeJsHtml(rc.reason) + '</div></div>';
    }
    html += '</div>';

    // Add new relation form
    html += '<div class="add-relation-form">' +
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
    html += '<div style="text-align:center;padding:16px;color:' + statusColor + ';font-weight:600;font-size:14px">Status: ' + p.status.toUpperCase() + '</div>';
  }

  // Show/hide regenerate button for update proposals
  var regenBtn = document.getElementById('regenerateBtn');
  if (regenBtn) {
    regenBtn.style.display = (p.proposal_type === 'update') ? '' : 'none';
  }

  // Disable Approve / Synopsis Only for LLM-error stubs whose synopsis was
  // never generated — applying one would wipe the live entry on Kanka.
  // Defense in depth: the server-side apply guard rejects them regardless
  // (keyboard shortcuts included).
  var isErrStub = p.proposal_type === 'update' && p._llm_error && !(p.proposed_entry || '').trim();
  ['approveBtn', 'approveSynopsisBtn'].forEach(function(id) {
    var btn = document.getElementById(id);
    if (!btn) return;
    btn.disabled = isErrStub;
    btn.title = isErrStub ? 'Synopsis was never generated \u2014 regenerate or edit it first' : '';
  });

  content.innerHTML = html;

  // ── Wire up relation type inputs (show Save on change) ───
  var relInputs = content.querySelectorAll('.rel-type-input');
  for (var i = 0; i < relInputs.length; i++) {
    (function(input) {
      var card = input.closest('.relation-card');
      var saveBtn = card.querySelector('.rel-save-btn');
      var targetInput = card.querySelector('.rel-target-input');

      function checkChanges() {
        var origValue = input.defaultValue;
        var currentVal = input.value.trim();
        var isNewType = currentVal && !knownRelationTypes.includes(currentVal);
        var hasChanges = currentVal !== origValue || isNewType;

        // Also check target changes
        if (targetInput) {
          var origTarget = targetInput.defaultValue;
          var curTarget = targetInput.value.trim();
          hasChanges = hasChanges || (curTarget !== origTarget);
        }

        saveBtn.style.display = hasChanges ? '' : 'none';
      }

      input.addEventListener('input', checkChanges);
      if (targetInput) {
        targetInput.addEventListener('input', checkChanges);
      }

      saveBtn.addEventListener('click', function() {
        saveRelationEdit(parseInt(input.dataset.index, 10));
      });
    })(relInputs[i]);
  }
}

function renderSyncContent(content) {
  if (currentTab !== 'sync') return;
  var jobStatus = currentSyncJob ? currentSyncJob.status : 'idle';

  // Build sync header with status badge and controls
  var btnText, btnClass;
  if (jobStatus === 'running') {
    btnText = 'Cancel Sync';
    btnClass = 'btn-danger';
  } else if (!currentSyncJob || jobStatus === 'completed' || jobStatus === 'error') {
    btnText = 'Run Sync';
    btnClass = 'btn-primary';
  } else if (jobStatus === 'cancelled') {
    btnText = 'Re-run Sync';
    btnClass = 'btn-primary';
  } else {
    btnText = 'Restart Sync';
    btnClass = 'btn-primary';
  }

  var html = '<div class="sync-progress-container">' +
    '<div class="sync-header">' +
      '<span class="sync-status-badge ' + jobStatus + '">' +
        '<span class="badge-dot"></span> ' + (jobStatus || 'idle').toUpperCase() +
      '</span>' +
      '<span class="sync-elapsed" id="syncElapsed"></span>' +
      '<span class="sync-count-summary" id="syncCountSummary"></span>' +
      '<button class="btn ' + btnClass + '" data-action="run-sync">' + btnText + '</button>' +
    '</div>';

  if (jobStatus === 'idle') {
    html += '<div style="padding:40px 20px;text-align:center;color:var(--text-dim);font-size:13px;">' +
      '<p>Run the sync pipeline to scan journal entries and extract entity updates.</p>' +
      '<p style="margin-top:8px;font-size:12px;">Entities will appear here in real-time as they are processed.</p></div>';
    html += skippedEntitiesSectionHtml();
    html += appliedChangesSectionHtml();
    content.innerHTML = html;
    return;
  }

  // Render journal groups with entity cards
  var order = syncJournalOrder || [];

  // If no explicit order yet, fall back to insertion order from syncEntities
  if (order.length === 0) {
    for (var k in syncEntities) {
      if (k.indexOf('::') !== -1 && !syncEntities[k]._meta) {
        var jn = syncEntities[k].journal_name;
        if (jn && order.indexOf(jn) === -1) order.push(jn);
      }
    }
  }

  for (var g = 0; g < order.length; g++) {
    var journalName = order[g];
    // Collect entities for this journal
    var entities = [];
    for (var k2 in syncEntities) {
      if (!syncEntities[k2]._meta && syncEntities[k2].journal_name === journalName) {
        entities.push(syncEntities[k2]);
      }
    }

    var doneCount = 0;
    for (var eIdx = 0; eIdx < entities.length; eIdx++) {
      if (entities[eIdx].status === 'done') doneCount++;
    }

    // Check if any entity in this journal has an error
    var hasError = false;
    for (var eIdx2 = 0; eIdx2 < entities.length; eIdx2++) {
      if (entities[eIdx2].error_message && entities[eIdx2].status === 'error') {
        hasError = true;
        break;
      }
    }

    html += '<div class="journal-group">' +
      '<div class="journal-group-header">&#128203; ' + escapeJsHtml(journalName) +
        '<span class="group-progress">(' + entities.length + ' entity' + (entities.length !== 1 ? 'ies' : '') + ', ' + doneCount + '/' + entities.length + ' done)</span>';
    if (hasError) {
      html += ' <button class="btn btn-retry-journal" data-action="retry-journal" data-journal="' + escapeAttr(journalName) + '" title="Re-run sync for this journal">&#8635; Re-sync</button>';
    }
    html += '</div>' +
      '<div class="entity-cards">';

    for (var e = 0; e < entities.length; e++) {
      var ent = entities[e];
      var iconMap = {'pending':'&#9675;', 'processing':'&#8635;', 'done':'&#10003;', 'skipped':'&#8617;', 'error':'&#10007;'};
      var icon = iconMap[ent.status] || '&#9675;';

      var errorHtml = '';
      if (ent.error_message) {
        var errId = 'err-' + Math.random().toString(36).substr(2, 8);
        errorHtml = '<span class="error-indicator" data-error-id="' + errId + '" data-action="toggle-error">&#9888;</span>' +
            '<div class="error-detail" id="' + errId + '" style="display:none;">' +
              escapeJsHtml(ent.error_message) +
              ' <span class="error-close" data-action="close-error" data-err="' + escapeAttr(errId) + '" style="cursor:pointer;margin-left:8px;color:var(--text-dim);">&#10007;</span>' +
            '</div>';
      }

      html += '<div class="entity-card status-' + ent.status + '">' +
          '<span class="entity-icon">' + icon + '</span>' +
          escapeJsHtml(ent.name) + errorHtml;

      // Show re-sync button for entities with errors
      if (ent.error_message && ent.status === 'error') {
        html += ' <button class="btn btn-retry-entity" data-action="retry-journal" data-journal="' + escapeAttr(journalName) + '" title="Re-run sync for this journal">&#8635;</button>';
      }

      html += '</div>';
    }

    html += '</div></div>'; // close entity-cards, journal-group
  }

  // If there are no entities yet but sync is running, show a loading hint
  if (order.length === 0) {
    html += '<div class="sync-empty-hint">Waiting for first entities...</div>';
  }

  html += skippedEntitiesSectionHtml();
  html += appliedChangesSectionHtml();

  html += '</div>'; // close sync-progress-container
  content.innerHTML = html;

  // Update count summary
  var totalCount = 0, totalDone = 0, totalSkipped = 0;
  for (var k3 in syncEntities) {
    if (!syncEntities[k3]._meta && syncEntities[k3].journal_name) {
      totalCount++;
      if (syncEntities[k3].status === 'done') totalDone++;
      else if (syncEntities[k3].status === 'skipped') totalSkipped++;
    }
  }
  var summaryEl = document.getElementById('syncCountSummary');
  if (summaryEl) {
    var parts = [totalCount + ' entities'];
    if (totalDone > 0) parts.push(totalDone + ' done');
    if (totalSkipped > 0) parts.push(totalSkipped + ' skipped');
    summaryEl.textContent = parts.join(', ');
  }
}

// ── Applied changes / journal revert ───────────────────────

function formatAppliedTimestamp(ts) {
  return (ts || '').replace('T', ' ').slice(0, 16);
}

function appliedChangesSectionHtml() {
  var html = '<div class="applied-changes">' +
    '<div class="applied-changes-header">&#128220; Applied changes</div>';

  if (!appliedJournals) {
    html += '<div class="applied-changes-empty">Loading&hellip;</div></div>';
    return html;
  }
  if (appliedJournals.length === 0) {
    html += '<div class="applied-changes-empty">No unreverted changes from any journal.</div></div>';
    return html;
  }

  for (var i = 0; i < appliedJournals.length; i++) {
    var j = appliedJournals[i];
    var metaParts = [j.change_count + ' change' + (j.change_count !== 1 ? 's' : '')];
    metaParts.push(j.batch_count + ' batch' + (j.batch_count !== 1 ? 'es' : ''));
    if (j.last_applied) metaParts.push('last applied ' + formatAppliedTimestamp(j.last_applied));

    var conflictHtml = '';
    if (j.conflicts && j.conflicts.length > 0) {
      var conflictNames = j.conflicts.map(function(c) { return c.name; }).join(', ');
      conflictHtml = '<span class="applied-conflict-flag" title="Changed again by a NEWER unreverted journal batch: ' +
        escapeJsHtml(conflictNames) + '">&#9888; conflicts</span>';
    }

    var entityPreview = (j.entity_names || []).slice(0, 3).join(', ');
    if ((j.entity_names || []).length > 3) entityPreview += ' \u2026';

    html += '<div class="applied-journal-row">' +
      '<div class="applied-journal-info">' +
        '<div class="applied-journal-title">' + escapeJsHtml(j.title || j.journal_key) + conflictHtml + '</div>' +
        '<div class="applied-journal-meta">' + escapeJsHtml(metaParts.join(' \u00b7 ')) + '</div>' +
        (entityPreview ? '<div class="applied-journal-entities">' + escapeJsHtml(entityPreview) + '</div>' : '') +
      '</div>' +
      '<button class="btn btn-danger btn-revert-journal" data-action="revert-journal" data-key="' + escapeAttr(j.journal_key) + '">Revert</button>' +
    '</div>';
  }
  html += '</div>';
  return html;
}

function loadAppliedJournals() {
  apiCall('/api/revert/journals', 'GET').then(function(result) {
    if (!result) return;
    appliedJournals = result.journals || [];
    if (currentTab === 'sync') _renderSyncContent();
  });
}

// ── Skipped entities / regenerate ───────────────────────

function loadSkippedEntities() {
  apiCall('/api/sync/entity-results?status=skipped', 'GET').then(function(result) {
    if (!result) return;
    skippedEntities = result.results || [];
    if (currentTab === 'sync') _renderSyncContent();
  });
}

function skippedEntitiesSectionHtml() {
  var html = '<div class="skipped-entities">' +
    '<div class="skipped-entities-header">&#9193; Skipped entities</div>';

  if (!skippedEntities) {
    html += '<div class="skipped-entities-empty">Loading&hellip;</div></div>';
    return html;
  }
  if (skippedEntities.length === 0) {
    html += '<div class="skipped-entities-empty">No entities were skipped by the latest syncs.</div></div>';
    return html;
  }

  // Group by journal (results come newest-first; keep insertion order)
  var groups = {};
  var order = [];
  for (var i = 0; i < skippedEntities.length; i++) {
    var r = skippedEntities[i];
    if (!groups[r.journal_name]) { groups[r.journal_name] = []; order.push(r.journal_name); }
    groups[r.journal_name].push(r);
  }

  for (var g = 0; g < order.length; g++) {
    var jn = order[g];
    html += '<div class="skipped-journal-group">' +
      '<div class="skipped-journal-title">' + escapeJsHtml(jn) + '</div>';
    var rows = groups[jn];
    for (var k = 0; k < rows.length; k++) {
      html += '<div class="skipped-entity-row">' +
        '<div class="skipped-entity-info">' +
          '<div class="skipped-entity-name">' + escapeJsHtml(rows[k].entity_name) + '</div>' +
          '<div class="skipped-entity-meta">skipped ' + formatAppliedTimestamp(rows[k].updated_at) + '</div>' +
        '</div>' +
        '<button class="btn btn-secondary btn-regen-entity" data-action="regen-skipped" data-journal="' +
          escapeAttr(jn) + '" data-entity="' + escapeAttr(rows[k].entity_name) + '">Regenerate</button>' +
      '</div>';
    }
    html += '</div>';
  }
  html += '</div>';
  return html;
}

async function regenerateSkippedEntity(journalName, entityName, btn) {
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="btn-spinner"></span>Regenerating\u2026';
  }
  var result = await apiCall('/api/sync/regenerate-entity', 'POST', {journal: journalName, entity: entityName});
  if (!result) {
    _restoreRegenButton(btn);
    return;
  }
  if (result.ok && result.status === 'queued') {
    showToast('Proposal queued for ' + entityName + ' \u2014 see the New tab', 'success');
    loadSkippedEntities();
    loadProposals();
  } else if (result.ok && result.status === 'skipped') {
    showToast('LLM still sees no meaningful change for ' + entityName, 'warning');
    loadSkippedEntities();
  } else {
    showToast('Regeneration failed: ' + (result.error || 'request error'), 'error');
    _restoreRegenButton(btn);
  }
}

function _restoreRegenButton(btn) {
  if (!btn) return;
  btn.disabled = false;
  btn.textContent = 'Regenerate';
}

async function revertJournal(journalKey) {
  var j = null;
  if (appliedJournals) {
    for (var i = 0; i < appliedJournals.length; i++) {
      if (appliedJournals[i].journal_key === journalKey) { j = appliedJournals[i]; break; }
    }
  }
  var title = j ? (j.title || j.journal_key) : journalKey;

  var msg = 'Revert all changes applied from "' + title + '"?\n\n';
  if (j && j.entity_names && j.entity_names.length) {
    msg += 'Entities affected:\n  - ' + j.entity_names.join('\n  - ') + '\n\n';
  }
  msg += 'Synopsis entries will be restored to their previous version and relation changes undone.';
  msg += '\nThis journal\u0027s proposals will be removed and it will be marked for re-sync \u2014 run Sync to regenerate fresh proposals for it.';
  if (j && j.conflicts && j.conflicts.length > 0) {
    msg += '\n\nWARNING: these entities were changed AGAIN by newer unreverted journal batches:\n  - ' +
      j.conflicts.map(function(c) { return c.name; }).join('\n  - ') +
      '\nReverting this journal would overwrite those newer changes.';
  }
  msg += '\n\nThis action cannot be undone from the UI.';
  if (!confirm(msg)) return;

  showLoading('Reverting journal changes...', 'Restoring Kanka state for: ' + title);
  var result = await apiCall('/api/revert/journal', 'POST', {journal_key: journalKey});
  hideLoading();
  if (!result || result.error) {
    showToast('Revert failed: ' + ((result && result.error) || 'request error'), 'error');
    return;
  }

  var n = (result.results || []).length;
  var fail = result.failed || 0;
  var removed = result.proposals_removed || 0;
  var toast = 'Reverted ' + n + ' change' + (n !== 1 ? 's' : '') + ' from "' + title + '"';
  if (removed) toast += ' \u2014 ' + removed + ' proposal(s) removed; run Sync to re-sync this journal';
  if (fail) {
    showToast(toast + ' (' + fail + ' failed \u2014 see server output)', 'warning');
  } else {
    showToast(toast, 'success');
  }
  if (result.warnings && result.warnings.length) {
    console.warn('Revert warnings:', result.warnings);
  }

  appliedJournals = null; // force a fresh fetch
  loadAppliedJournals();
  loadProposals();
}

async function selectProposal(i) {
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
      for (var sk in syncEntities) {
        if (syncEntities[sk]._meta) continue;
        if (syncEntities[sk].name === proposals[i].entity_name && syncEntities[sk].journal_name) {
          realJournalForMatch = syncEntities[sk].journal_name;
          break;
        }
      }
    }

    // Find the resolved proposal in the server response, matching name + journal.
    for (var j = 0; j < result.length; j++) {
      if (result[j].entity_name === proposals[i].entity_name &&
          !result[j]._sync_placeholder) {
        var matchJournal = result[j].source_journal || '';
        // Match by the resolved real journal when possible.
        if ((realJournalForMatch && matchJournal === realJournalForMatch) ||
            (!realJournalForMatch && matchJournal === placeholderJournal)) {
          proposals[i] = result[j];
          selectedIndex = i;
          renderSidebar();
          if (editingField) cancelEdit();
          renderContent();
          showToast('Proposal loaded', 'success');
          return;
        }
      }
    }

    // If not found yet, the sync may still be running — keep placeholder selected.
    // Do NOT fall through to a wrong-journal match.  The saved selection id
    // uses the resolved journal so it will match once the real data arrives.
    selectedIndex = i;
    renderSidebar();
    if (editingField) cancelEdit();
    renderContent();
    return;
  }

  // Set selection and auto-expand the containing journal group
  selectedIndex = i;
  var p = proposals[i];
  var jName = p.source_journal || 'Uncategorized';
  if (!treeState.per_tab[currentTab]) {
    treeState.per_tab[currentTab] = { expanded: [], selected_id: null };
  }
  treeState.per_tab[currentTab].selected_id = jName + '::' + p.entity_name;  // stable identifier per tab
  var expanded = getCurrentExpanded();
  if (expanded.indexOf(jName) === -1) {
    expanded.push(jName);
  }
  saveTreeState();

  if (editingField) cancelEdit();
  renderSidebar();
  renderContent();
}

// ── Text utilities ────────────────────────────────────────

function escapeHtml(text) {
  var div = document.createElement('div');
  div.appendChild(document.createTextNode(text || ''));
  return div.innerHTML;
}

function escapeJsHtml(str) {
  // escapeHtml covers & < >; the quote escape keeps the result safe when a
  // consumer embeds it in a JS string literal. (Trailing backslash/newline
  // replacements that used to live here were verified no-ops — removed.)
  var escaped = (escapeHtml(str || '')).replace(/'/g, "\\'");
  return escaped.replace(/\r\n/g, '<br>').replace(/\r/g, '<br>').replace(/\n/g, '<br>');
}

// Attribute-value escaping for href/src (R-N2): escapeHtml covers & < >, so
// quotes get explicit entity treatment.
function escapeAttr(str) {
  return escapeHtml(str || '').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function stripHtml(html) {
  var tmp = document.createElement('div');
  tmp.innerHTML = html || '';
  return tmp.textContent || tmp.innerText || '';
}

function renderJournalLinks(text) {
  return escapeJsHtml(text);
}

// Source-journal link builder (R-N2): only real https:// URLs become anchors
// (blocks javascript:/data: URLs); the attribute value is escaped.
function sourceJournalLink(url) {
  if (!url || url.indexOf('https://') !== 0) return '';
  return '<a href="' + escapeAttr(url) + '" target="_blank" rel="noopener noreferrer">';
}

// ── Diff helpers (LCS-based line diff) ───────────────────

function normalizeDiffLines(text) {
  // Strip HTML and trim each line to avoid false diffs from whitespace
  // differences introduced by <p>, </p>, or other block-level tags.
  var stripped = stripHtml(text || '');
  return stripped.split('\n').map(function(l){ return l.trim(); });
}

function computeDiff(oldLines, newLines) {
  // Returns array of {type:'keep'|'del'|'add', line: string}
  var m = oldLines.length, n = newLines.length;
  if (m === 0 && n === 0) return [];

  // Build LCS table bottom-up
  var dp = [];
  for (var i = 0; i <= m; i++) {
    dp[i] = new Array(n + 1).fill(0);
  }
  for (var i = m - 1; i >= 0; i--) {
    for (var j = n - 1; j >= 0; j--) {
      if (oldLines[i] === newLines[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  // Backtrack to produce operations
  var ops = [];
  var i = 0, j = 0;
  while (i < m || j < n) {
    if (i < m && j < n && oldLines[i] === newLines[j]) {
      ops.push({ type: 'keep', line: oldLines[i] });
      i++; j++;
    } else if (i < m && (j >= n || dp[i][j] === dp[i + 1][j])) {
      ops.push({ type: 'del', line: oldLines[i] });
      i++;
    } else {
      ops.push({ type: 'add', line: newLines[j] });
      j++;
    }
  }
  return ops;
}

function renderUnifiedDiff(prevText, newText) {
  var prevLines = normalizeDiffLines(prevText);
  var newLines = normalizeDiffLines(newText);
  var ops = computeDiff(prevLines, newLines);

  // Check if there are actual changes
  var hasChanges = false;
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type !== 'keep') { hasChanges = true; break; }
  }
  if (!hasChanges) {
    return '<div class="empty-diff">No changes</div>';
  }

  var html = '';
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type === 'keep') {
      html += '<div class="diff-line" style="padding-left:20px;color:var(--text-dim)">' + escapeJsHtml(ops[i].line) + '</div>';
    } else if (ops[i].type === 'del') {
      html += '<div class="diff-line diff-del">' + escapeJsHtml(ops[i].line) + '</div>';
    } else {
      html += '<div class="diff-line diff-add">' + renderJournalLinks(ops[i].line) + '</div>';
    }
  }
  return html;
}

function renderSideBySideDiff(prevText, newText) {
  var prevLines = normalizeDiffLines(prevText);
  var newLines = normalizeDiffLines(newText);
  var ops = computeDiff(prevLines, newLines);

  // Check if there are actual changes
  var hasChanges = false;
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type !== 'keep') { hasChanges = true; break; }
  }
  if (!hasChanges) {
    return '<div class="empty-diff">No changes</div>';
  }

  // Group operations into rows: each row has at most one old-line and one new-line
  var rows = [];
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type === 'keep') {
      rows.push({ left: ops[i].line, right: ops[i].line });
    } else if (ops[i].type === 'del' && i + 1 < ops.length && ops[i + 1].type === 'add') {
      // Paired change — show old and new on same row
      rows.push({ left: ops[i].line, right: ops[i + 1].line });
      i++;
    } else if (ops[i].type === 'del') {
      rows.push({ left: ops[i].line, right: null });
    } else {
      rows.push({ left: null, right: ops[i].line });
    }
  }

  var html = '<div class="diff-columns">';
  // Left column header + content
  html += '<div class="diff-column diff-column-left"><div class="diff-col-header">Previous</div>';
  for (var r = 0; r < rows.length; r++) {
    if (rows[r].left !== null) {
      var leftClass = (rows[r].right === null || rows[r].left !== rows[r].right) ? 'diff-del' : 'diff-keep';
      html += '<div class="diff-line ' + leftClass + '">' + escapeJsHtml(rows[r].left) + '</div>';
    } else {
      html += '<div class="diff-line diff-empty"></div>';
    }
  }
  html += '</div>';

  // Right column header + content
  html += '<div class="diff-column diff-column-right"><div class="diff-col-header">Proposed</div>';
  for (var r = 0; r < rows.length; r++) {
    if (rows[r].right !== null) {
      var rightClass = (rows[r].left === null || rows[r].left !== rows[r].right) ? 'diff-add' : 'diff-keep';
      html += '<div class="diff-line ' + rightClass + '">' + renderJournalLinks(rows[r].right) + '</div>';
    } else {
      html += '<div class="diff-line diff-empty"></div>';
    }
  }
  html += '</div></div>';

  return html;
}

function toggleDiffView() {
  if (editingField) return;
  diffViewMode = diffViewMode === 'unified' ? 'side-by-side' : 'unified';
  renderContent();
}

// ── API calls ─────────────────────────────────────────────

async function apiCall(url, method, body) {
  try {
    var opts = {
      method: method,
      headers: {'Content-Type': 'application/json'}
    };
    if (body !== undefined && body !== null) {
      opts.body = JSON.stringify(body);
    }
    var res = await fetch(url, opts);
    if (!res.ok) {
      // Surface the server's actionable message (e.g. apply-guard rejections
      // like "Regenerate the proposal first") instead of a bare "HTTP 409".
      var msg = 'HTTP ' + res.status;
      try {
        var errBody = await res.json();
        if (errBody && errBody.sync_message) msg = errBody.sync_message;
        else if (errBody && errBody.error) msg = errBody.error;
      } catch (e2) { /* non-JSON error body */ }
      throw new Error(msg);
    }
    return await res.json();
  } catch (e) {
    showToast('Error: ' + e.message, 'error');
    return null;
  }
}

// ── Actions ───────────────────────────────────────────────

// Stable server-side ID of the currently selected proposal (R-N1). Every
// proposal route is addressed by proposal_id, never by positional index —
// returns null when nothing is selected or the proposal has no ID.
function currentProposalId() {
  if (selectedIndex === null || selectedIndex < 0 || selectedIndex >= proposals.length) return null;
  var qp = proposals[selectedIndex];
  return (qp && qp.proposal_id) ? qp.proposal_id : null;
}

async function approveAll() {
  if (selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }
  if (editingField) await saveEdit();
  var oldIndex = selectedIndex;
  showLoading('Approving proposal...', 'This may take a moment while changes are synced to Kanka.');
  apiCall('/api/proposals/' + pid + '/status', 'POST', {status: 'approved_all'})
    .then(async function(data) {
      hideLoading();
      if (!data) return;
      proposals[selectedIndex] = data.proposal;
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
      saveTreeState();  // persist current expand state alongside new proposal data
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
    .catch(function() { hideLoading(); });
}

// Batch-approve every pending proposal of one journal, applied sequentially
// through the existing per-proposal status endpoint (same trusted apply path
// as the per-proposal Approve button, incl. revert logging).
async function batchApproveJournal(journalName) {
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
  } catch (e) { /* status endpoint unreachable: fall through; placeholders skipped below */ }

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
  targets.sort(function(a, b) {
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
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({status: 'approved_all'})
        });
      } catch (e) {
        failed.push(tgt.name + ' (network error)');
        continue;
      }
      if (res.ok) { okCount++; continue; }
      var errMsg = 'HTTP ' + res.status;
      try {
        var errBody = await res.json();
        if (errBody && errBody.sync_message) errMsg = errBody.sync_message;
        else if (errBody && errBody.error) errMsg = errBody.error;
      } catch (e2) { /* non-JSON error body */ }
      failed.push(tgt.name + ' (' + errMsg + ')');
    }
  } finally {
    _batchApproving = false;
    hideLoading();
  }

  loadProposals(); // refresh queue + tree-state and re-render

  if (failed.length === 0) {
    showToast('Approved ' + okCount + '/' + total + ' for \u201C' + journalName + '\u201D', 'success');
  } else if (okCount > 0) {
    showToast('Approved ' + okCount + '/' + total + ' — failed: ' + failed.join('; '), 'warning');
  } else {
    showToast('Batch approve failed for \u201C' + journalName + '\u201D: ' + failed.join('; '), 'error');
  }
}

async function approveSynopsisOnly() {
  if (selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }
  if (editingField) await saveEdit();
  var oldIndex = selectedIndex;
  showLoading('Syncing synopsis to Kanka...', 'Updating the wiki entry.');
  apiCall('/api/proposals/' + pid + '/status', 'POST', {status: 'approved_synopsis_only'})
    .then(async function(data) {
      hideLoading();
      if (!data) return;
      proposals[selectedIndex] = data.proposal;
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
      saveTreeState();  // persist current expand state alongside new proposal data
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
    .catch(function() { hideLoading(); });
}

async function rejectCurrent() {
  if (selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }
  var oldIndex = selectedIndex;
  if (editingField) await saveEdit();
  apiCall('/api/proposals/' + pid + '/status', 'POST', {status: 'rejected'})
    .then(async function(data) {
      hideLoading();
      if (!data) return;
      proposals[selectedIndex] = data.proposal;
      // Refresh the full proposal list from server before advancing.
      var fresh = await apiCall('/api/proposals', 'GET');
      if (fresh) {
        proposals.length = 0;
        for (var i = 0; i < fresh.length; i++) {
          proposals.push(fresh[i]);
        }
      }
      _advance(oldIndex);
      saveTreeState();  // persist current expand state alongside new proposal data
      showToast('Rejected', 'error');
    });
}

function _advance(fromIndex) {
  var visible = getVisibleIndices();
  // Try forward first, then backward (forward works for full list,
  // backward is needed when items are removed from a filtered tab)
  for (var i = 0; i < visible.length; i++) {
    if (visible[i] > fromIndex) {
      selectedIndex = visible[i];
      renderSidebar();
      renderContent();
      return;
    }
  }
  for (var j = visible.length - 1; j >= 0; j--) {
    selectedIndex = visible[j];
    renderSidebar();
    renderContent();
    return;
  }
  selectedIndex = null;
  renderSidebar();
  renderContent();
}

// ── Editor ────────────────────────────────────────────────

function startEdit(field) {
  editingField = field;
  renderContent();
  var editor = document.getElementById('synopsisEditor');
  if (editor) {
    editingOriginal = editor.value;
    editor.focus();
    editor.selectionStart = editor.value.length;
  }
}

async function saveEdit() {
  if (selectedIndex === null || !editingField) return;
  var pid = currentProposalId();
  if (!pid) return;  // no server ID to save against (e.g. sync placeholder)
  var editor = document.getElementById('synopsisEditor');
  var text = editor.value;
  var fieldKey = editingField === 'synopsis' ? (proposals[selectedIndex].proposal_type === 'new_entity' ? 'draft_entry' : 'proposed_entry') : null;

  if (fieldKey) {
    var result = await apiCall('/api/proposals/' + pid + '/edit', 'POST', {entry: text});
    if (result && result.proposal) {
      proposals[selectedIndex] = result.proposal;
      editingField = null;
      renderSidebar();
      renderContent();
      saveTreeState();  // persist state alongside edited proposal
      showToast('Changes saved', 'success');
    }
  }
}

function cancelEdit() {
  editingField = null;
  renderContent();
}

// ── Relation management ───────────────────────────────────

async function saveRelationEdit(idx) {
  if (selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }
  var p = proposals[selectedIndex];
  var rc = p.relation_changes[idx];

  // Read the edited value from the inline input
  var input = document.querySelector('.rel-type-input[data-index="' + idx + '"]');
  var newRelation = (input ? input.value : '').trim();

  if (!newRelation) {
    showToast('Relation type is required', 'error');
    return;
  }

  // If this is a new type, register it first
  if (!knownRelationTypes.includes(newRelation)) {
    var createResult = await apiCall('/api/known-relation-types', 'POST', {label: newRelation});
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
    owner_name: rc.owner_name || ''  // preserve for reciprocals
  });

  if (result && result.proposal) {
    proposals[selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState();  // persist state alongside updated relation
    showToast('Relation updated', 'success');
  }
}

async function addRelation() {
  if (selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }
  var target = document.getElementById('newRelTarget').value.trim();
  var action = document.getElementById('newRelAction').value;
  var relation = document.getElementById('newRelRelation').value.trim();
  var attitude = document.getElementById('newRelAttitude').value.trim();

  if (!target || !relation) { showToast('Target and relation are required', 'error'); return; }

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
  if (!knownRelationTypes.includes(relation)) {
    var createResult = await apiCall('/api/known-relation-types', 'POST', {label: relation});
    if (createResult && createResult.ok) {
      knownRelationTypes.push(relation);
      // Rebuild datalist option without full reload
      var dl = document.getElementById('relationTypeDatalist');
      if (dl) {
        var opt = document.createElement('option');
        opt.value = relation;  // DOM property assignment — no HTML escaping needed
        dl.appendChild(opt);
      }
    }
  }

  var result = await apiCall('/api/proposals/' + pid + '/relation', 'POST', {
    action: action, target_name: target, target_entity_id: entityId,
    relation: relation, attitude: attitude, reason: '', owner_name: ''
  });
  if (result && result.proposal) {
    proposals[selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState();  // persist state alongside added relation
    showToast('Relation added', 'success');
    // Clear form
    document.getElementById('newRelTarget').value = '';
    document.getElementById('newRelRelation').value = '';
    document.getElementById('newRelAttitude').value = '';
  }
}

async function deleteRelation(idx) {
  if (selectedIndex === null) return;
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }
  var p = proposals[selectedIndex];
  var rel = p.relation_changes[idx];
  var result = await apiCall('/api/proposals/' + pid + '/relation', 'POST', {
    action: 'delete', target_name: rel.target_name
  });
  if (result && result.proposal) {
    proposals[selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState();  // persist state alongside deleted relation
    showToast('Relation deleted', 'success');
    // Refresh known types in case this was the last use of a type
    loadKnownTypes();
  }
}

// ── Truncation regeneration ───────────────────────────────

async function regenerateProposal() {
  if (selectedIndex === null) return;
  var p = proposals[selectedIndex];
  if (!p) { showToast('No proposal selected', 'error'); return; }
  if (p.proposal_type !== 'update' && p.proposal_type !== 'new_entity') { showToast('Only update and new-entity proposals can be regenerated', 'error'); return; }
  var pid = currentProposalId();
  if (!pid) { showToast('No proposal selected.', 'error'); return; }

  showLoading('Regenerating proposal...', 'Contacting LLM for fresh output — this may take a moment.');

  var result = await apiCall('/api/proposals/' + pid + '/regenerate', 'POST');
  hideLoading();
  if (!result) return;

  if (result.ok) {
    proposals[selectedIndex] = result.proposal;
    renderSidebar();
    renderContent();
    saveTreeState();  // persist state alongside regenerated proposal
    showToast('Regeneration successful — proposal updated with fresh LLM output.', 'success');
  } else {
    var msg = result.error || 'Regeneration failed';
    showToast(msg, 'error');
  }
}

// ── Toast notifications ───────────────────────────────────

function showToast(message, type) {
  var toast = document.getElementById('toast');
  toast.textContent = message;
  toast.className = 'toast toast-' + type + ' show';
  setTimeout(function(){ toast.classList.remove('show'); }, 7000);
}

// ── Loading overlay ───────────────────────────────────────

var _loadingRefreshInterval = null;

function showLoading(message, detail) {
  var overlay = document.getElementById('loadingOverlay');
  var textEl = document.getElementById('loadingText');
  var detailEl = document.getElementById('loadingDetail');
  overlay.classList.add('visible');
  if (textEl) textEl.textContent = message || 'Processing...';
  if (detailEl) detailEl.textContent = detail || '';

  // Auto-refresh the loading status from server while sync is running
  if (_loadingRefreshInterval) clearInterval(_loadingRefreshInterval);
  _loadingRefreshInterval = setInterval(function() {
    fetch('/api/sync/status')
      .then(function(r){ return r.json(); })
      .then(function(data) {
        if (data && data.active && data.jobs && data.jobs.length > 0) {
          var job = data.jobs[0];
          var statusText = 'Status: ' + job.status.toUpperCase();
          if (job.output_lines_count > 0) {
            statusText += ' — ' + job.output_lines_count + ' lines';
          }
          if (detailEl) detailEl.textContent = statusText;
        } else {
          clearInterval(_loadingRefreshInterval);
          _loadingRefreshInterval = null;
        }
      })
      .catch(function() {});
  }, 1000);
}

function hideLoading() {
  var overlay = document.getElementById('loadingOverlay');
  overlay.classList.remove('visible');
  if (_loadingRefreshInterval) {
    clearInterval(_loadingRefreshInterval);
    _loadingRefreshInterval = null;
  }
}

// ── Keyboard shortcuts ────────────────────────────────────

document.addEventListener('keydown', function(e) {
  if (editingField || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;

  switch(e.key.toLowerCase()) {
    case 'n': {
      var visible = getVisibleIndices();
      var pos = visible.indexOf(selectedIndex);
      if (pos !== null && pos < visible.length - 1) {
        selectedIndex = visible[pos + 1];
        renderSidebar();
        renderContent();
      }
      break;
    }
    case 'p': {
      var visible2 = getVisibleIndices();
      var pos2 = visible2.indexOf(selectedIndex);
      if (pos2 !== null && pos2 > 0) {
        selectedIndex = visible2[pos2 - 1];
        renderSidebar();
        renderContent();
      }
      break;
    }
    case 'e': e.preventDefault(); if (!editingField) startEdit('synopsis'); break;
    case 'a': approveAll(); break;
    case 's': approveSynopsisOnly(); break;
    case 'r': rejectCurrent(); break;
    case 'g': regenerateProposal(); break;
    case 'q': window.close(); break;
  }
});

// ── Shortcuts dropdown toggle ─────────────────────────────

function toggleShortcuts() {
  var dd = document.getElementById('shortcutsDropdown');
  dd.classList.toggle('visible');
}

function hideShortcuts() {
  var dd = document.getElementById('shortcutsDropdown');
  if (dd) dd.classList.remove('visible');
}

// Close shortcuts dropdown when clicking outside
document.addEventListener('click', function(e) {
  var dd = document.getElementById('shortcutsDropdown');
  var btn = document.getElementById('shortcutToggle');
  if (dd && dd.classList.contains('visible') && !dd.contains(e.target) && !btn.contains(e.target)) {
    hideShortcuts();
  }
});

// ── Escape key to cancel editing ──────────────────────────

document.addEventListener('keydown', function(e) {
  if (e.key === 'Escape') hideShortcuts();
  if (e.key !== 'Escape' || !editingField) return;
  var editor = document.getElementById('synopsisEditor');
  if (!editor) return;
  var hasChanges = editor.value !== editingOriginal;
  if (hasChanges && !confirm('Discard unsaved changes?')) return;
  cancelEdit();
});

// ── Completion summary banner ─────────────────────────────

function showCompletionSummary(total, done, skipped, errors, proposals) {
  var content = document.getElementById('content');
  if (!content || currentTab !== 'sync') return;

  var parts = [total + ' entity' + (total !== 1 ? 'ies' : '') + ' processed'];
  if (done > 0) parts.push(done + ' done');
  if (skipped > 0) parts.push(skipped + ' skipped');
  if (errors > 0) parts.push(errors + ' error' + (errors !== 1 ? '' : 's'));

  var html = '<div class="sync-summary-banner">' +
      '<span class="sync-summary-text">&#10003; Sync complete \u2014 ' + parts.join(', ') + '</span>' +
      '<button class="btn btn-primary" data-action="review-new" style="margin-left:12px;">Review New Proposals \u2192</button>' +
    '</div>';

  var container = content.querySelector('.sync-progress-container');
  if (container) {
    container.insertAdjacentHTML('afterbegin', html);
  } else {
    content.innerHTML = html + content.innerHTML;
  }
}

function reviewNewProposals() {
  stopElapsedTimer();
  currentTab = 'new';
  selectedIndex = null;
  renderSidebar();
  var visible = getVisibleIndices();
  if (visible.length > 0) {
    selectedIndex = visible[0];
  }
  renderContent();
}

// ── Elapsed time timer (setInterval, runs continuously) ───

var _elapsedInterval = null;

function startElapsedTimer() {
  if (_elapsedInterval) return; // already running
  function tick() {
    if (!currentSyncJob || !currentSyncJob.started_at) { clearInterval(_elapsedInterval); _elapsedInterval = null; return; }
    var el = document.getElementById('syncElapsed');
    if (el) {
      var elapsed = Math.floor((Date.now() - currentSyncJob.started_at) / 1000);
      var mins = Math.floor(elapsed / 60);
      var secs = elapsed % 60;
      el.textContent = mins + 'm ' + (secs < 10 ? '0' : '') + secs + 's';
    }
  }
  _elapsedInterval = setInterval(tick, 1000);
}

function stopElapsedTimer() {
  if (_elapsedInterval) {
    clearInterval(_elapsedInterval);
    _elapsedInterval = null;
  }
}

// ── Inline error expand/collapse ──────────────────────────

function toggleErrorDetail(indicator) {
  var errId = indicator.getAttribute('data-error-id');
  var detail = document.getElementById(errId);
  if (detail) {
    detail.style.display = detail.style.display === 'none' ? 'block' : 'none';
  }
}

function closeErrorDetail(errId) {
  var detail = document.getElementById(errId);
  if (detail) detail.style.display = 'none';
}

// ── Journal retry (re-run a single journal through the pipeline) ───────────

async function retryJournal(journalName) {
  if (!confirm('Re-run sync for "' + journalName + '"?\nThis will re-process all entities in this journal.')) return;

  // Close any existing retry SSE connection
  if (retryEventSource) {
    retryEventSource.close();
    retryEventSource = null;
  }

  showLoading('Re-syncing journal...', 'Processing: ' + journalName);

  var result = await apiCall('/api/sync/retry-journal', 'POST', {journal: journalName});
  if (!result || !result.job_id) {
    hideLoading();
    showToast('Failed to start retry', 'error');
    return;
  }

  // Connect to SSE stream for this retry job
  _retryReconnects = 0;
  _connectRetryStream(result.job_id);
}

// Cap on consecutive idle-timeout reconnects for the retry stream.
var _RETRY_RECONNECT_LIMIT = 50;

function _connectRetryStream(jobId) {
  retryEventSource = new EventSource('/api/sync/output?job_id=' + encodeURIComponent(jobId));

  retryEventSource.addEventListener('entity_progress', function(e) {
    _retryReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try { data = JSON.parse(e.data); } catch (_) { return; }
    if (!data.name || !data.journal_name) return;
    _addJournalGroup(data.journal_name);
    var key = data.journal_name + '::' + data.name;
    syncEntities[key] = {
      name: data.name,
      journal_name: data.journal_name,
      status: data.status || 'processing',
      error_message: data.error_message || null,
    };
    _renderSyncContent();
  });

  retryEventSource.addEventListener('proposal_pushed', function(e) {
    var data;
    try { data = JSON.parse(e.data); } catch (_) { return; }
    if (!data.name || !data.type) return;
    // Update proposals list in background
    loadProposals();
  });

  retryEventSource.addEventListener('status_change', function(e) {
    var data;
    try { data = JSON.parse(e.data); } catch (_) { return; }
    if (data.status === 'running') {
      // Update badge in-place
      var header = document.querySelector('.sync-header');
      if (header) {
        var badge = header.querySelector('.sync-status-badge');
        if (badge) {
          badge.className = 'sync-status-badge running';
          badge.innerHTML = '<span class="badge-dot"></span> RUNNING';
        }
      }
    } else if (data.status === 'completed' || data.status === 'error') {
      stopElapsedTimer();
      var header = document.querySelector('.sync-header');
      if (header) {
        var badge = header.querySelector('.sync-status-badge');
        if (badge) {
          badge.className = 'sync-status-badge ' + data.status;
          badge.innerHTML = '<span class="badge-dot"></span> ' + data.status.toUpperCase();
        }
      }
    }
  });

  retryEventSource.addEventListener('end', function(e) {
    var endStatus = '';
    try { endStatus = (JSON.parse(e.data) || {}).status || ''; } catch (_) { endStatus = ''; }
    if (endStatus === 'running') {
      // Idle timeout mid-run: reconnect; buffered events replay on reconnect.
      if (retryEventSource) { retryEventSource.close(); retryEventSource = null; }
      _retryReconnects++;
      if (_retryReconnects <= _RETRY_RECONNECT_LIMIT) {
        setTimeout(function() {
          if (retryEventSource) return; // another retry already took over
          _connectRetryStream(jobId);
        }, 300);
      } else {
        _giveUpRetry();
      }
      return;
    }
    _finalizeRetry();
  });

  retryEventSource.onerror = function() {
    if (!retryEventSource) return;
    // Stream dropped without 'end' (network drop), or a reconnect landed on
    // an already-finished job (the server 404s those). Poll status: finalize
    // if terminal, otherwise try to reconnect.
    retryEventSource.close();
    retryEventSource = null;
    fetch('/api/sync/status')
      .then(function(r){ return r.json(); })
      .then(function(data) {
        var job = _findStatusJob(data, jobId);
        if (job && (job.status === 'completed' || job.status === 'error' || job.status === 'cancelled')) {
          _finalizeRetry();
        } else if (_retryReconnects <= _RETRY_RECONNECT_LIMIT) {
          _retryReconnects++;
          setTimeout(function() {
            if (retryEventSource) return;
            _connectRetryStream(jobId);
          }, 300);
        } else {
          _giveUpRetry();
        }
      })
      .catch(function() { _giveUpRetry(); });
  };
}

function _finalizeRetry() {
  if (retryEventSource) {
    retryEventSource.close();
    retryEventSource = null;
  }
  hideLoading();
  _renderSyncContent();
  // Refresh proposals from server to pick up any new ones
  loadProposals();
  showToast('Journal re-sync complete', 'success');
}

function _giveUpRetry() {
  if (retryEventSource) {
    retryEventSource.close();
    retryEventSource = null;
  }
  hideLoading();
  _renderSyncContent();
  showToast('Connection lost during re-sync', 'error');
}

// ── Sync pipeline runner (typed SSE dispatch) ─────────────

function _addJournalGroup(journalName) {
  if (!syncEntities['__journal_order__']) { syncEntities['__journal_order__'] = []; }
  var order = syncEntities['__journal_order__'];
  if (order.indexOf(journalName) === -1) {
    order.push(journalName);
    syncJournalOrder = order.slice(); // snapshot
  }
}

function _renderSyncContent() {
  renderSyncContent(document.getElementById('content'));

  // Always compute and display current elapsed time after rendering.
  // This covers tab switches (where RAF may have been paused) and any gap
  // between SSE events while waiting for the LLM.
  if (currentSyncJob && currentSyncJob.started_at) {
    var el = document.getElementById('syncElapsed');
    if (el) {
      var elapsed = Math.floor((Date.now() - currentSyncJob.started_at) / 1000);
      var mins = Math.floor(elapsed / 60);
      var secs = elapsed % 60;
      el.textContent = mins + 'm ' + (secs < 10 ? '0' : '') + secs + 's';
    }
  }
}

async function runSync() {
  if (currentSyncJob && currentSyncJob.status === 'running') {
    // Cancel: close EventSource and notify server to stop ingest thread
    if (syncEventSource) {
      syncEventSource.close();
      syncEventSource = null;
    }
    var jobId = currentSyncJob.job_id;
    apiCall('/api/sync/cancel?job_id=' + encodeURIComponent(jobId), 'POST')
      .catch(function() { /* best-effort */ });
    stopElapsedTimer();
    // Optimistically mark as cancelled in UI
    currentSyncJob.status = 'cancelled';
    _renderSyncContent();
    return;
  }

  // Clear previous sync state
  syncEntities = {};
  syncJournalOrder = [];

  var result = await apiCall('/api/sync/run', 'POST');
  if (!result || !result.job_id) return;

  currentSyncJob = { job_id: result.job_id, status: 'running', started_at: Date.now() };
  startElapsedTimer();
  renderContent();

  // Connect to SSE stream with typed event listeners
  _syncEnded = false;   // fresh run: re-enable onerror handling
  _syncReconnects = 0;  // reset idle-reconnect guard
  _connectSyncStream(result.job_id);
}

// ── Sync SSE stream lifecycle ──────────────────────────────

// Find a job in a /api/sync/status payload by id (falls back to newest job).
function _findStatusJob(data, jobId) {
  if (!data || !Array.isArray(data.jobs)) return null;
  for (var i = 0; i < data.jobs.length; i++) {
    if (data.jobs[i].job_id === jobId) return data.jobs[i];
  }
  return data.jobs.length > 0 ? data.jobs[data.jobs.length - 1] : null;
}

// Cap on consecutive idle-timeout reconnects that deliver no live events —
// beyond this we fall back to status polling instead of reopening streams.
var _SYNC_RECONNECT_LIMIT = 200;

function _connectSyncStream(jobId) {
  syncEventSource = new EventSource('/api/sync/output?job_id=' + encodeURIComponent(jobId));

  // Connection error / unexpected close — poll server for actual status.
  // Catches stream closures without an 'end' event (network drop) and
  // reconnects that land on an already-finished job (the server 404s those),
  // preventing the UI from staying stuck in "running" forever.
  syncEventSource.onerror = function() {
    if (!syncEventSource || _syncEnded) return;  // already cleaned up by _finalizeSync
    if (!currentSyncJob || currentSyncJob.status !== 'running') return;
    fetch('/api/sync/status')
      .then(function(r){ return r.json(); })
      .then(function(data) {
        var job = _findStatusJob(data, currentSyncJob.job_id);
        if (!job) return;
        currentSyncJob.status = job.status;
        _renderSyncContent();
        if (job.status in { completed: 1, error: 1, cancelled: 1 }) {
          // Job finished while disconnected — finalize so the New tab picks
          // up proposals queued after the drop.
          _finalizeSync(job.status);
        }
      })
      .catch(function() { /* best-effort */ });
  };

  // Entity progress events — entity cards update in real-time
  syncEventSource.addEventListener('entity_progress', function(e) {
    _syncReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try { data = JSON.parse(e.data); } catch (_) { return; }
    if (!data.name || !data.journal_name) return;

    // Track journal group order (first-seen)
    _addJournalGroup(data.journal_name);

    // Update entity state
    var key = data.journal_name + '::' + data.name;
    syncEntities[key] = {
      name: data.name,
      journal_name: data.journal_name,
      status: data.status || 'processing',
      error_message: data.error_message || null,
    };

    // Also update matching placeholder in proposals sidebar with real journal name.
    // Run when source_journal is 'Syncing...' OR when it's still a _sync_placeholder
    // (idempotent — won't re-set if already correct).
    for (var pi = 0; pi < proposals.length; pi++) {
      if (!proposals[pi]._sync_placeholder) continue;
      if (proposals[pi].entity_name !== data.name) continue;
      // Only update when the journal differs from what we already have.
      if (proposals[pi].source_journal === data.journal_name) break; // already correct
      proposals[pi].source_journal = data.journal_name;
      break;
    }

    _renderSyncContent();
  });

  // Live proposal insertion — proposals appear in "New" tab as they're queued
  syncEventSource.addEventListener('proposal_pushed', function(e) {
    _syncReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try { data = JSON.parse(e.data); } catch (_) { return; }
    if (!data.name || !data.type) return;

    // Prefer the journal from the SSE event payload (set by Phase 1 backend fix).
    // Fall back to syncEntities lookup (entity_progress events), then 'Syncing...'.
    var realJournal = data.journal || '';
    if (!realJournal) {
      for (var sk in syncEntities) {
        if (syncEntities[sk]._meta) continue;
        if (syncEntities[sk].name === data.name && syncEntities[sk].journal_name) {
          realJournal = syncEntities[sk].journal_name;
          break;
        }
      }
    }

    // Create a minimal placeholder proposal for sidebar display
    var placeholder = {
      entity_name: data.name,
      source_journal: realJournal || 'Syncing...',
      proposal_type: data.type === 'new_entity' ? 'new_entity' : 'update',
      entity_kind: data.kind || '',
      suggested_type: data.suggested_type || (data.kind || ''),
      status: 'pending',
      _sync_placeholder: true, // marks this as a live-insert placeholder
    };

    // Avoid duplicate entries for the same entity+journal combo.
    // An entity can appear in multiple journals, each producing a separate
    // proposal — so we deduplicate by (entity_name + source_journal).
    var found = false;
    for (var i2 = 0; i2 < proposals.length; i2++) {
      if (proposals[i2].entity_name === data.name &&
          proposals[i2].source_journal === placeholder.source_journal) {
        if (proposals[i2]._sync_placeholder) {
          // Update existing placeholder with fresh data
          Object.assign(proposals[i2], placeholder);
        }
        found = true;
        break;
      }
    }
    if (!found) {
      proposals.push(placeholder);
      // Auto-expand the journal group in the 'new' tab regardless of which
      // tab is currently active — so when the user switches to 'New', the
      // journal tree is already expanded.
      var jName = placeholder.source_journal || 'Syncing...';
      var newExpanded = (treeState.per_tab.new && Array.isArray(treeState.per_tab.new.expanded))
        ? treeState.per_tab.new.expanded : [];
      if (newExpanded.indexOf(jName) === -1) {
        newExpanded.push(jName);
        // Save directly to the 'new' tab's state
        apiCall('/api/tree-state', 'POST', {
          per_tab: { new: { expanded: newExpanded } }
        }).catch(function() {});
      }
    }

    updateStats();
    renderSidebar();
  });

  // Status change events — sync header badge updates
  syncEventSource.addEventListener('status_change', function(e) {
    var data;
    try { data = JSON.parse(e.data); } catch (_) { return; }
    if (data.status) {
      _syncReconnects = 0; // live event: reset the idle-reconnect guard
      currentSyncJob.status = data.status;
      // Always stop the timer on terminal status — guards against the
      // 'end' event not arriving (e.g. dropped connection).
      if (data.status in { completed: 1, error: 1, cancelled: 1 }) {
        stopElapsedTimer();
      }
      // Do NOT call _renderSyncContent() for terminal statuses here.
      // The 'end' event fires after all buffered entity_progress events
      // have been emitted, so we wait until then to re-render with
      // complete data. Just update the badge in-place.
      if (data.status !== 'running') {
        var header = document.querySelector('.sync-header');
        if (header) {
          var badge = header.querySelector('.sync-status-badge');
          if (badge) {
            badge.className = 'sync-status-badge ' + data.status;
            badge.innerHTML = '<span class="badge-dot"></span> ' + data.status.toUpperCase();
          }
        }
      } else {
        _renderSyncContent();
      }
    }
  });

  // Stream end — the payload tells us whether the job is really done or the
  // stream just hit its idle timeout while the job keeps running.
  syncEventSource.addEventListener('end', function(e) {
    var endStatus = '';
    try { endStatus = (JSON.parse(e.data) || {}).status || ''; } catch (_) { endStatus = ''; }
    if (endStatus === 'running') {
      // Idle timeout mid-run: reconnect to the same job. Frames emitted
      // during the gap stay in the server-side buffer and replay on the
      // new connection — nothing is lost.
      if (syncEventSource) { syncEventSource.close(); syncEventSource = null; }
      _syncReconnects++;
      if (_syncReconnects <= _SYNC_RECONNECT_LIMIT) {
        setTimeout(function() {
          if (_syncEnded || !currentSyncJob || currentSyncJob.job_id !== jobId) return;
          if (currentSyncJob.status !== 'running') return;
          _connectSyncStream(jobId);
        }, 300);
      } else {
        // Guard against a pathological reconnect loop: poll status instead.
        _pollSyncStatusUntilDone(jobId);
      }
      return;
    }
    // Terminal end — or a legacy bare 'end' frame (no payload): finalize.
    _finalizeSync(endStatus || (currentSyncJob ? currentSyncJob.status : 'completed'));
  });
}

// Poll /api/sync/status every 2 s until the job leaves 'running', then
// finalize. Fallback when SSE reconnects keep hitting idle timeouts.
function _pollSyncStatusUntilDone(jobId) {
  var interval = setInterval(function() {
    fetch('/api/sync/status')
      .then(function(r){ return r.json(); })
      .then(function(data) {
        var job = _findStatusJob(data, jobId);
        if (!job || job.status !== 'running') {
          clearInterval(interval);
          _finalizeSync(job ? job.status : 'error');
          return;
        }
        currentSyncJob.status = job.status;
        _renderSyncContent();
      })
      .catch(function() { /* keep polling */ });
  }, 2000);
}

// Finalize a sync run: stop stream/timer, show the completion summary, and
// refresh proposals so the New tab shows everything the server recorded.
function _finalizeSync(status) {
  _syncEnded = true;        // MUST be set: blocks onerror reconnection race
  if (syncEventSource) {    // double-check in case close() already nullified it
    syncEventSource.close();
    syncEventSource = null;
  }
  stopElapsedTimer();
  if (status && currentSyncJob) currentSyncJob.status = status;
  _renderSyncContent();

  // Show completion summary before refreshing proposals
  var totalEntities = 0, doneCount = 0, skippedCount = 0, errorCount = 0;
  for (var k in syncEntities) {
    if (!syncEntities[k]._meta && syncEntities[k].journal_name) {
      totalEntities++;
      if (syncEntities[k].status === 'done') doneCount++;
      else if (syncEntities[k].status === 'skipped') skippedCount++;
      else if (syncEntities[k].status === 'error') errorCount++;
    }
  }

  showCompletionSummary(totalEntities, doneCount, skippedCount, errorCount, 0);

  // Refresh the persisted skipped-entities panel (Sync tab)
  loadSkippedEntities();

  // Refresh proposals from server to fill in full data
  loadProposals();
}

// ── Proposal loading ────────────────────────────────────

function loadProposals() {
  treeStateVersion++; // bump so saveTreeState can detect a refetch in progress
  Promise.all([
    fetch('/api/proposals').then(function(r){ return r.json(); }),
    fetch('/api/tree-state').then(function(r){ return r.json(); }).catch(function(){ return { per_tab: {} }; })
  ]).then(function(results) {
    var proposalsData = results[0];
    treeState = results[1] || { per_tab: {} };

    // Resolve a placeholder's real journal via syncEntities.
    function resolvePlaceholderJournal(p) {
      if (p.source_journal !== 'Syncing...') return p.source_journal;
      for (var sk in syncEntities) {
        if (syncEntities[sk]._meta) continue;
        if (syncEntities[sk].name === p.entity_name && syncEntities[sk].journal_name) {
          return syncEntities[sk].journal_name;
        }
      }
      return 'Syncing...';
    }

    var serverMap = {};
    for (var si = 0; si < proposalsData.length; si++) {
      var key = proposalsData[si].entity_name.toLowerCase();
      if (!serverMap[key]) { serverMap[key] = []; }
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
          proposals[pi] = match || serverMap[pKey][0];  // fallback to first for non-placeholders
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
    if (currentTab === 'new') {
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
    selectedIndex = null;
    var savedSelectedId = getCurrentSelectedId();
    if (savedSelectedId !== null) {
      for (var i = 0; i < proposals.length; i++) {
        var p = proposals[i];
        var jName = p.source_journal || 'Uncategorized';
        var id = jName + '::' + p.entity_name;
        if (id === savedSelectedId) {
          selectedIndex = i;
          break;
        }
      }
      // Fallback: try resolving the journal part of savedSelectedId via
      // syncEntities in case it was saved with 'Syncing...' before Phase 1 data arrived.
      if (selectedIndex === null && savedSelectedId.indexOf('::') !== -1) {
        var savedParts = savedSelectedId.split('::');
        var savedEntityName = savedParts.pop();
        var savedJournalPart = savedParts.join('::');
        for (var i2 = 0; i2 < proposals.length; i2++) {
          if (proposals[i2].entity_name !== savedEntityName) continue;
          var rj = resolvePlaceholderJournal(proposals[i2]);
          if ((savedJournalPart === 'Syncing...' && rj !== 'Uncategorized') || savedJournalPart === rj) {
            selectedIndex = i2;
            break;
          }
        }
      }
    }

    // Visibility check: if restored selection points to a proposal not visible in this tab, clear it
    var visIndices = getVisibleIndices();
    if (selectedIndex !== null && visIndices.indexOf(selectedIndex) === -1) {
      selectedIndex = null;
      if (treeState.per_tab[currentTab]) {
        treeState.per_tab[currentTab].selected_id = null;
        saveTreeState();
      }
    }

    applyDefaultExpandState();

    updateStats();
    renderSidebar();
    renderContent();
  })
  .catch(function() { /* silently ignore — keep current state */ });
}

// ── Init ──────────────────────────────────────────────────

// ── Delegated click dispatcher ───────────────────────────
//
// Replaces inline onclick string handlers: rendered HTML carries
// data-action + data-* params and one document-level listener dispatches.
// closest() picks the innermost action element, so nested actions (journal
// header vs its batch-approve button) need no stopPropagation.

document.addEventListener('click', function(e) {
  var el = e.target.closest('[data-action]');
  if (!el) return;
  var ds = el.dataset;
  switch (ds.action) {
    case 'switch-tab': switchTab(ds.tab); break;
    case 'toggle-journal': toggleJournalGroup(ds.journal); break;
    case 'batch-approve': batchApproveJournal(ds.journal); break;
    case 'select-proposal': selectProposal(parseInt(ds.index, 10)); break;
    case 'regenerate': regenerateProposal(); break;
    case 'toggle-diff': toggleDiffView(); break;
    case 'edit': startEdit(ds.field); break;
    case 'delete-relation': deleteRelation(parseInt(ds.index, 10)); break;
    case 'add-relation': addRelation(); break;
    case 'run-sync': runSync(); break;
    case 'retry-journal': retryJournal(ds.journal); break;
    case 'toggle-error': toggleErrorDetail(el); break;
    case 'close-error': closeErrorDetail(ds.err); break;
    case 'revert-journal': revertJournal(ds.key); break;
    case 'regen-skipped': regenerateSkippedEntity(ds.journal, ds.entity, el); break;
    case 'review-new': reviewNewProposals(); break;
  }
});

// Static action-bar / edit-banner buttons: wired once at startup (no inline
// onclick in index.html).
function wireStaticHandlers() {
  var wiring = [
    ['saveEditBtn', saveEdit],
    ['cancelEditBtn', cancelEdit],
    ['approveBtn', approveAll],
    ['approveSynopsisBtn', approveSynopsisOnly],
    ['regenerateBtn', regenerateProposal],
    ['rejectBtn', rejectCurrent],
    ['shortcutToggle', toggleShortcuts],
  ];
  for (var i = 0; i < wiring.length; i++) {
    var el = document.getElementById(wiring[i][0]);
    if (el) el.addEventListener('click', wiring[i][1]);
  }
}

async function initApp() {
  wireStaticHandlers();
  await Promise.all([
    loadKnownTypes().catch(function(){ /* empty datalist is fine */ }),
    new Promise(function(resolve) { loadProposals(); resolve(); })
  ]);
  loadEntities(); // fire-and-forget, parallel with loadKnownTypes
}

initApp();

setInterval(updateStats, 5000);

// ── Background sync indicator (header bar when pipeline runs) ──

function updateSyncIndicator() {
  var indicator = document.getElementById('syncIndicator');
  if (!indicator) return;
  if (currentSyncJob && currentSyncJob.status === 'running') {
    var statusText = 'Sync: Running';
    // Count entities in sync state for the header bar
    var entityCount = 0;
    for (var k4 in syncEntities) {
      if (!syncEntities[k4]._meta && syncEntities[k4].journal_name) entityCount++;
    }
    if (entityCount > 0) {
      statusText += ' — ' + entityCount + ' entities';
    }
    document.getElementById('syncIndicatorText').textContent = statusText;
    indicator.style.display = 'flex';
  } else {
    indicator.style.display = 'none';
  }
}
