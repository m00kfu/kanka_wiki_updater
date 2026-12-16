// tree.js — sidebar rendering (journal tree) + tree expand/selection persistence.
import { apiCall } from './api.js';
import { getCurrentExpanded, getCurrentSelectedId, getJournalGroups, getPending, proposals, state } from './state.js';
import { escapeAttr, escapeJsHtml } from './util.js';

var saveTreeTimeout = null;

export function saveTreeState() {
  if (saveTreeTimeout) clearTimeout(saveTreeTimeout);
  var snapshotVersion = state.treeStateVersion; // capture current version
  saveTreeTimeout = setTimeout(function () {
    // Skip the POST if loadProposals() refetched since this timer was scheduled.
    // A stale write could overwrite the new selection with a pre-replacement id.
    if (state.treeStateVersion !== snapshotVersion) return;
    apiCall('/api/tree-state', 'POST', {
      per_tab: { [state.currentTab]: { expanded: getCurrentExpanded(), selected_id: getCurrentSelectedId() } },
    }).catch(function () {});
  }, 500);
}

export function toggleJournalGroup(journalName) {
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

export function updateStats() {
  const pending = getPending(proposals);
  const applied = proposals.filter((p) => p.status === 'applied').length;
  const rejected = proposals.filter((p) => p.status === 'rejected').length;
  document.getElementById('stats').textContent = pending.length + ' pending | ' + applied + ' approved | ' + rejected + ' rejected';
  const total = proposals.length;
  const done = applied + rejected;
  const pct = total ? (done / total) * 100 : 0;
  document.getElementById('progressFill').style.width = pct + '%';
}

export function renderSidebar() {
  var sidebar = document.getElementById('sidebar');
  var html =
    '<div class="tab-bar" id="tabBar">' +
    '<button class="tab-btn ' +
    (state.currentTab === 'new' ? 'active' : 'inactive') +
    '" data-tab="new" data-action="switch-tab">New</button>' +
    '<button class="tab-btn ' +
    (state.currentTab === 'reviewed' ? 'active' : 'inactive') +
    '" data-tab="reviewed" data-action="switch-tab">Reviewed</button>' +
    '<button class="tab-btn ' +
    (state.currentTab === 'sync' ? 'active' : 'inactive') +
    '" data-tab="sync" data-action="switch-tab">Sync</button>' +
    '</div>';
  html += '<div class="sidebar-list">';

  var pending = proposals.filter(function (p) {
    return p.status === 'pending';
  });
  if (state.currentTab === 'new') {
    // New entities first, then updates — preserve insertion order within each group
    pending.sort(function (a, b) {
      var aNew = a.proposal_type === 'new_entity' ? 0 : 1;
      var bNew = b.proposal_type === 'new_entity' ? 0 : 1;
      return aNew - bNew;
    });
  }

  var filtered =
    state.currentTab === 'new'
      ? pending
      : proposals.filter(function (p) {
          return p.status !== 'pending';
        });

  // Build visible indices from filtered list (preserving original array positions)
  var visibleIndices = [];
  for (var fi = 0; fi < filtered.length; fi++) {
    visibleIndices.push(proposals.indexOf(filtered[fi]));
  }

  // Group by journal
  var grouped = getJournalGroups(proposals, visibleIndices);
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
    if (state.currentTab === 'new' && pendingCount > 0) {
      html +=
        '<button class="btn btn-batch-approve" data-action="batch-approve" data-journal="' +
        escapeAttr(jName) +
        '" title="Approve all pending proposals for this journal">&#10003; Approve all (' +
        pendingCount +
        ')</button>';
    }
    html += '<span class="group-count">(' + childIndices.length + ')</span>';
    html += '</div>';

    // Child proposals — only rendered when expanded
    if (isExpanded) {
      html += '<ul class="journal-children">';
      for (var ci = 0; ci < childIndices.length; ci++) {
        var cIdx = childIndices[ci];
        var p = proposals[cIdx];
        var isActive = cIdx === state.selectedIndex ? ' active' : '';
        var kind = p.proposal_type === 'new_entity' ? 'NEW' : 'UPD';
        var badgeClass = p.proposal_type === 'new_entity' ? 'badge-new' : 'badge-upd';
        var statusBadge = '';
        if (p.status === 'applied') {
          statusBadge = '<span style="color:var(--green);font-weight:700;">&#10003;</span>';
        } else if (p.status === 'rejected') {
          statusBadge = '<span style="color:var(--red);font-weight:700;">&#10007;</span>';
        }
        var placeholderClass = p._sync_placeholder ? ' sync-placeholder' : '';

        html +=
          '<li class="proposal-item' +
          isActive +
          placeholderClass +
          '" data-action="select-proposal" data-index="' +
          cIdx +
          '">' +
          '<div class="name"><span class="badge ' +
          badgeClass +
          '">' +
          kind +
          '</span>' +
          escapeJsHtml(p.entity_name) +
          statusBadge +
          '</div>' +
          '<div class="meta">' +
          escapeJsHtml(p.proposal_type === 'new_entity' ? p.suggested_type : p.entity_kind || '') +
          '</div></li>';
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