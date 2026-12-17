// tree.js — sidebar rendering (journal tree) + tree expand/selection persistence.
// renderSidebar builds DOM nodes (createElement/textContent) — no HTML string
// templates, so there is no escaping surface (audit item 17 C3).
import { apiCall } from './api.js';
import { getCurrentExpanded, getCurrentSelectedId, getJournalGroups, getPending, proposals, state } from './state.js';
import { appendTextWithBreaks, makeEl } from './util.js';

var saveTreeTimeout = null;
// Last tab rendered into the sidebar — used to reset scroll on tab switches.
var lastRenderedTab = null;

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

  var tabBar = makeEl('div', 'tab-bar');
  tabBar.id = 'tabBar';
  var tabs = [
    ['new', 'New'],
    ['reviewed', 'Reviewed'],
    ['sync', 'Sync'],
  ];
  for (var t = 0; t < tabs.length; t++) {
    var tabBtn = makeEl('button', 'tab-btn ' + (state.currentTab === tabs[t][0] ? 'active' : 'inactive'), tabs[t][1]);
    tabBtn.dataset.tab = tabs[t][0];
    tabBtn.dataset.action = 'switch-tab';
    tabBar.appendChild(tabBtn);
  }

  var list = makeEl('div', 'sidebar-list');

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

    var pendingCount = 0;
    for (var bpi = 0; bpi < childIndices.length; bpi++) {
      var bp = proposals[childIndices[bpi]];
      if (bp && bp.status === 'pending' && !bp._sync_placeholder) pendingCount++;
    }

    var group = makeEl('div', 'tree-journal-group' + (isExpanded ? '' : ' collapsed'));

    var header = makeEl('div', 'tree-journal-header');
    header.dataset.action = 'toggle-journal';
    header.dataset.journal = jName;
    header.appendChild(makeEl('span', 'group-toggle', isExpanded ? '\u25bc' : '\u25b6'));
    var nameSpan = makeEl('span', 'group-name');
    appendTextWithBreaks(nameSpan, jName);
    header.appendChild(nameSpan);
    if (state.currentTab === 'new' && pendingCount > 0) {
      var batchBtn = makeEl('button', 'btn btn-batch-approve', '\u2713 Approve all (' + pendingCount + ')');
      batchBtn.dataset.action = 'batch-approve';
      batchBtn.dataset.journal = jName;
      batchBtn.title = 'Approve all pending proposals for this journal';
      header.appendChild(batchBtn);
    }
    header.appendChild(makeEl('span', 'group-count', '(' + childIndices.length + ')'));
    group.appendChild(header);

    // Child proposals — only rendered when expanded
    if (isExpanded) {
      var ul = makeEl('ul', 'journal-children');
      for (var ci = 0; ci < childIndices.length; ci++) {
        var cIdx = childIndices[ci];
        var p = proposals[cIdx];
        var isNew = p.proposal_type === 'new_entity';
        var li = makeEl('li', 'proposal-item' + (cIdx === state.selectedIndex ? ' active' : '') + (p._sync_placeholder ? ' sync-placeholder' : ''));
        li.dataset.action = 'select-proposal';
        li.dataset.index = String(cIdx);

        var nameDiv = makeEl('div', 'name');
        nameDiv.appendChild(makeEl('span', 'badge ' + (isNew ? 'badge-new' : 'badge-upd'), isNew ? 'NEW' : 'UPD'));
        appendTextWithBreaks(nameDiv, p.entity_name);
        if (p.status === 'applied') {
          var okBadge = makeEl('span', '', '\u2713');
          okBadge.style.cssText = 'color:var(--green);font-weight:700;';
          nameDiv.appendChild(okBadge);
        } else if (p.status === 'rejected') {
          var noBadge = makeEl('span', '', '\u2717');
          noBadge.style.cssText = 'color:var(--red);font-weight:700;';
          nameDiv.appendChild(noBadge);
        }
        li.appendChild(nameDiv);

        var metaDiv = makeEl('div', 'meta');
        appendTextWithBreaks(metaDiv, isNew ? p.suggested_type : p.entity_kind || '');
        li.appendChild(metaDiv);
        ul.appendChild(li);
      }
      group.appendChild(ul);
    }

    list.appendChild(group);
  }

  if (visibleIndices.length === 0) {
    var empty = makeEl('div', 'empty-state', 'No proposals in this tab.');
    empty.style.cssText = 'padding:40px 16px;text-align:center;color:var(--text-dim);';
    list.appendChild(empty);
  }

  // Preserve the scroll position across re-renders: the sidebar list is a
  // brand-new element every render, so scrollTop would otherwise reset to 0
  // and the list would jump around on every click. On a tab switch, start
  // fresh at the top instead. The browser clamps the restored value when the
  // new content is shorter (e.g. after collapsing a group).
  var prevList = sidebar.querySelector('.sidebar-list');
  var restoreScrollTop = lastRenderedTab === state.currentTab && prevList ? prevList.scrollTop : 0;
  lastRenderedTab = state.currentTab;

  sidebar.replaceChildren(tabBar, list);
  list.scrollTop = restoreScrollTop;
}