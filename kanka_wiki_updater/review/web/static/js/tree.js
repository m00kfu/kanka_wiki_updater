// tree.js — sidebar rendering (journal tree) + tree expand/selection persistence.
// renderSidebar builds DOM nodes (createElement/textContent) — no HTML string
// templates, so there is no escaping surface (audit item 17 C3).
import { apiCall } from './api.js';
import { getCurrentExpanded, getCurrentSelectedId, getJournalGroups, getPending, proposals, state } from './state.js';
import { appendTextWithBreaks, makeEl } from './util.js';

var saveTreeTimeout = null;
// Pending debounced save, captured at schedule time (M8): { tab, expanded,
// selected_id }. The tab may switch (or a refetch may replace treeState)
// between schedule and fire — the POST must carry the state that was current
// when the change happened, not the destination tab's.
var pendingSave = null;
// Last tab rendered into the sidebar — used to reset scroll on tab switches.
var lastRenderedTab = null;
// M19: the entrance animation (fadeUp) runs on the first sidebar paint only
// — later re-renders (selection changes, n/p navigation, tab switches)
// rebuild every <li> and would otherwise replay it.
var _firstSidebarPaint = false;

function postTreeState(save) {
  return apiCall('/api/tree-state', 'POST', {
    per_tab: { [save.tab]: { expanded: save.expanded, selected_id: save.selected_id } },
  });
}

export function saveTreeState() {
  if (saveTreeTimeout) clearTimeout(saveTreeTimeout);
  // `expanded` is the live per-tab array (ensureTabState), so mutations
  // before the timer fires are kept in the captured save.
  pendingSave = {
    tab: state.currentTab,
    expanded: getCurrentExpanded(),
    selected_id: getCurrentSelectedId(),
  };
  saveTreeTimeout = setTimeout(function () {
    saveTreeTimeout = null;
    var save = pendingSave;
    pendingSave = null;
    if (save) postTreeState(save);
  }, 500);
}

// Persist any pending debounced save immediately. loadProposals awaits this
// before refetching so the write lands server-side before the GET snapshot
// (H5): without the flush the refetch both cancels the pending save and
// replaces in-memory state with the stale server copy. Never rejects.
export function flushTreeState() {
  if (saveTreeTimeout) {
    clearTimeout(saveTreeTimeout);
    saveTreeTimeout = null;
  }
  var save = pendingSave;
  if (!save) return Promise.resolve();
  pendingSave = null;
  // apiCall never rejects (see api.js contract), so no error handler is
  // needed here — a .then/no-op .catch pair would be dead code.
  return postTreeState(save);
}

// Merge a /api/tree-state response into state.treeState instead of replacing
// (H5). Tabs absent from the response keep their local entry. A save
// scheduled while the fetch was in flight is NEWER than the server snapshot:
// keep the captured local entry for that tab (its pending POST persists it).
// A null/invalid response (fetch failed) is a no-op — keep prior state
// rather than wiping expanded state.
export function applyServerTreeState(serverState) {
  if (!serverState || !serverState.per_tab) return;
  var perTab = state.treeState.per_tab;
  for (var tab in serverState.per_tab) {
    perTab[tab] = serverState.per_tab[tab];
  }
  if (pendingSave) {
    perTab[pendingSave.tab] = { expanded: pendingSave.expanded, selected_id: pendingSave.selected_id };
  }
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
  // Expanding a group near the bottom of the sidebar renders its children
  // below the fold — bring the group's header to the top of the list and
  // reveal the children so the expansion is actually visible.
  if (idx === -1) revealExpandedGroup(journalName);
}

// Scroll the sidebar list so a just-expanded group's own header sits at the
// top of the list viewport, with its children below. renderSidebar restores
// the previous scrollTop, so without this a group at the bottom of the list
// (e.g. the last journal) expands out of sight. Rules: no-op when the
// children are already fully inside the list viewport (no scroll jump);
// otherwise bring the group's header to the viewport top — clamped to the
// scroll range, so the last journals (little content below) settle as low as
// possible while staying visible. Never scrolls up.
function revealExpandedGroup(journalName) {
  var sidebar = document.getElementById('sidebar');
  var listEl = sidebar ? sidebar.querySelector('.sidebar-list') : null;
  if (!listEl) return;

  // Linear scan by dataset — no CSS-selector construction from the journal
  // name (names may contain quotes; same pattern as the focus restoration in
  // renderSidebar).
  var groups = listEl.querySelectorAll('.tree-journal-group');
  for (var i = 0; i < groups.length; i++) {
    var header = groups[i].querySelector('.tree-journal-header');
    if (!header || header.dataset.journal !== journalName) continue;
    var ul = groups[i].querySelector('ul.journal-children');
    if (!ul) return; // no children rendered — nothing to reveal

    // Geometry relative to the list viewport (rect-relative math avoids
    // offsetTop/offsetParent pitfalls with nested static elements).
    var headerRect = header.getBoundingClientRect();
    var listRect = listEl.getBoundingClientRect();
    var ulRect = ul.getBoundingClientRect();
    var relHeaderTop = headerRect.top - listRect.top;
    var relUlBottom = ulRect.bottom - listRect.top;
    if (relUlBottom <= listEl.clientHeight) return; // children already fully visible

    var delta = relHeaderTop; // bring the journal's own header to the viewport top
    if (delta <= 0) return; // already at/above the top — never scroll up

    var maxScroll = listEl.scrollHeight - listEl.clientHeight;
    listEl.scrollTop = Math.max(0, Math.min(listEl.scrollTop + delta, maxScroll));
    return;
  }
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
  tabBar.setAttribute('role', 'tablist');
  tabBar.setAttribute('aria-label', 'Views');
  var tabs = [
    ['new', 'New'],
    ['reviewed', 'Reviewed'],
    ['sync', 'Sync'],
  ];
  for (var t = 0; t < tabs.length; t++) {
    var tabBtn = makeEl('button', 'tab-btn ' + (state.currentTab === tabs[t][0] ? 'active' : 'inactive'), tabs[t][1]);
    tabBtn.dataset.tab = tabs[t][0];
    tabBtn.dataset.action = 'switch-tab';
    tabBtn.id = 'tab-' + tabs[t][0];
    tabBtn.setAttribute('role', 'tab');
    tabBtn.setAttribute('aria-selected', state.currentTab === tabs[t][0] ? 'true' : 'false');
    tabBtn.setAttribute('aria-controls', 'content'); // APG tabs pattern: the tab declares the panel it controls
    tabBtn.type = 'button'; // consistent with the other M23 buttons; no <form> ancestor today, but stay safe
    tabBar.appendChild(tabBtn);
  }
  // M23: arrow-key focus movement across the tab buttons (manual activation —
  // Enter/Space activates natively; stray arrows must not trip switchTab's
  // unsaved-edit confirm). The listener lives on the freshly built bar: it is
  // discarded together with the element on the next render, so no re-wiring
  // and no leak.
  tabBar.addEventListener('keydown', function (e) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'Home' && e.key !== 'End') return;
    var btns = tabBar.querySelectorAll('.tab-btn');
    var idx = -1;
    for (var i = 0; i < btns.length; i++) {
      if (btns[i] === document.activeElement) {
        idx = i;
        break;
      }
    }
    if (idx === -1) return;
    e.preventDefault();
    var next;
    if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = btns.length - 1;
    else if (e.key === 'ArrowRight') next = (idx + 1) % btns.length;
    else next = (idx - 1 + btns.length) % btns.length;
    btns[next].focus();
  });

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

    // M23: the header is a native <button> (keyboard toggle target) inside a
    // flex row wrapper; the batch-approve button is a SIBLING of the header —
    // nested buttons are invalid HTML/ARIA. The toggle glyph comes solely from
    // the CSS ::before rule (.tree-journal-header .group-toggle::before); the
    // span carries no text (a second mechanism here double-rendered the glyph)
    // and is aria-hidden — aria-expanded conveys the state to AT instead.
    var row = makeEl('div', 'tree-journal-row');
    var header = makeEl('button', 'tree-journal-header');
    header.type = 'button';
    header.dataset.action = 'toggle-journal';
    header.dataset.journal = jName;
    header.setAttribute('aria-expanded', isExpanded ? 'true' : 'false');
    var toggleGlyph = makeEl('span', 'group-toggle');
    toggleGlyph.setAttribute('aria-hidden', 'true');
    header.appendChild(toggleGlyph);
    var nameSpan = makeEl('span', 'group-name');
    appendTextWithBreaks(nameSpan, jName);
    header.appendChild(nameSpan);
    header.appendChild(makeEl('span', 'group-count', '(' + childIndices.length + ')'));
    row.appendChild(header);
    if (state.currentTab === 'new' && pendingCount > 0) {
      var batchBtn = makeEl('button', 'btn btn-batch-approve', '\u2713 Approve all (' + pendingCount + ')');
      batchBtn.dataset.action = 'batch-approve';
      batchBtn.dataset.journal = jName;
      batchBtn.title = 'Approve all pending proposals for this journal';
      batchBtn.type = 'button';
      row.appendChild(batchBtn);
    }
    group.appendChild(row);

    // Child proposals — only rendered when expanded
    if (isExpanded) {
      var ul = makeEl('ul', 'journal-children');
      for (var ci = 0; ci < childIndices.length; ci++) {
        var cIdx = childIndices[ci];
        var p = proposals[cIdx];
        var isNew = p.proposal_type === 'new_entity';
        var li = makeEl(
          'li',
          'proposal-item' +
            (cIdx === state.selectedIndex ? ' active' : '') +
            (p._sync_placeholder ? ' sync-placeholder' : '') +
            (_firstSidebarPaint ? '' : ' animate-in'),
        );
        li.dataset.action = 'select-proposal';
        li.dataset.index = String(cIdx);
        // M23: tab stop + Enter/Space activation (the delegated keydown in
        // main.js synthesizes the click). aria-current marks the selection.
        li.tabIndex = 0;
        if (cIdx === state.selectedIndex) li.setAttribute('aria-current', 'true');

        var nameDiv = makeEl('div', 'name');
        nameDiv.appendChild(makeEl('span', 'badge ' + (isNew ? 'badge-new' : 'badge-upd'), isNew ? 'NEW' : 'UPD'));
        appendTextWithBreaks(nameDiv, p.entity_name);
        if (p.status === 'applied') {
          var okBadge = makeEl('span', 'status-icon-ok', '\u2713');
          nameDiv.appendChild(okBadge);
        } else if (p.status === 'rejected') {
          var noBadge = makeEl('span', 'status-icon-no', '\u2717');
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
    var empty = makeEl('div', 'empty-state tree-empty', 'No proposals in this tab.');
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

  // M23: keyboard focus does not survive replaceChildren — capture the
  // focused tab button / journal header / batch-approve button / proposal
  // item and re-focus its rebuilt twin (same data-tab / data-journal /
  // data-index). Linear scan on
  // dataset: journal names may contain quotes, so no CSS-selector
  // construction (cf. closeErrorDetail). If the target is gone (e.g. the
  // group collapsed away), focus falls back to body naturally.
  var prevActive = document.activeElement;
  var refocusKind = null;
  var refocusTab = null;
  var refocusJournal = null;
  var refocusIndex = null;
  if (prevActive && sidebar.contains(prevActive)) {
    if (prevActive.classList.contains('tab-btn')) {
      // Enter-activating a tab re-renders the bar: keep focus on the twin so
      // arrow-key roving continues to work after a switch.
      refocusKind = 'tab';
      refocusTab = prevActive.dataset.tab;
    } else if (prevActive.classList.contains('tree-journal-header')) {
      refocusKind = 'journal';
      refocusJournal = prevActive.dataset.journal;
    } else if (prevActive.classList.contains('btn-batch-approve')) {
      // Enter on "Approve all" re-renders too — restore the twin button, or
      // fall back to the journal header when nothing is left to approve.
      refocusKind = 'batch';
      refocusJournal = prevActive.dataset.journal;
    } else if (prevActive.classList.contains('proposal-item')) {
      refocusKind = 'proposal';
      refocusIndex = prevActive.dataset.index;
    }
  }

  sidebar.replaceChildren(tabBar, list);
  list.scrollTop = restoreScrollTop;

  if (refocusKind === 'tab') {
    var tabBtns = tabBar.querySelectorAll('.tab-btn');
    for (var ti = 0; ti < tabBtns.length; ti++) {
      if (tabBtns[ti].dataset.tab === refocusTab) {
        tabBtns[ti].focus();
        break;
      }
    }
  } else if (refocusKind === 'journal') {
    var headers = list.querySelectorAll('.tree-journal-header');
    for (var hi = 0; hi < headers.length; hi++) {
      if (headers[hi].dataset.journal === refocusJournal) {
        headers[hi].focus();
        break;
      }
    }
  } else if (refocusKind === 'batch') {
    var batchTwin = null;
    var batchBtns = list.querySelectorAll('.btn-batch-approve');
    for (var bi = 0; bi < batchBtns.length; bi++) {
      if (batchBtns[bi].dataset.journal === refocusJournal) {
        batchTwin = batchBtns[bi];
        break;
      }
    }
    if (!batchTwin) {
      // Button gone (nothing left to approve) — fall back to the journal header.
      var hdrs = list.querySelectorAll('.tree-journal-header');
      for (var hj = 0; hj < hdrs.length; hj++) {
        if (hdrs[hj].dataset.journal === refocusJournal) {
          batchTwin = hdrs[hj];
          break;
        }
      }
    }
    if (batchTwin) batchTwin.focus();
  } else if (refocusKind === 'proposal') {
    var items = list.querySelectorAll('.proposal-item');
    for (var ii = 0; ii < items.length; ii++) {
      if (items[ii].dataset.index === refocusIndex) {
        items[ii].focus();
        break;
      }
    }
  }

  // M23: #content is the tab panel for the current view (renderSidebar runs
  // on every tab change, so the labelledby stays in sync).
  var contentEl = document.getElementById('content');
  if (contentEl) {
    contentEl.setAttribute('role', 'tabpanel');
    contentEl.setAttribute('aria-labelledby', 'tab-' + state.currentTab);
  }

  // M19: subsequent paints skip the entrance animation (see _firstSidebarPaint).
  _firstSidebarPaint = true;
}