// state.js — all mutable application state + APP_DATA bootstrap + selectors.
//
// The server-seeded proposal queue arrives via window.APP_DATA, set by the
// inline bootstrap script in index.html before this module loads (Flask's
// tojson output is -escaped, the XSS guard for the bootstrap). The array is
// exported as a const and only ever mutated in place (index assignment,
// push, length = 0), never rebound, so every module shares one queue.

export const proposals =
  typeof window !== 'undefined' && window.APP_DATA && Array.isArray(window.APP_DATA.proposals)
    ? window.APP_DATA.proposals
    : [];

// Every previously-global mutable value lives here as one object so modules
// can read/write it without import-binding gymnastics (ES module bindings are
// read-only outside their declaring module).
export const state = {
  selectedIndex: null,
  currentTab: 'new', // default tab
  appliedJournals: null, // cache for /api/revert/journals (Sync tab)
  skippedEntities: null, // cache for /api/sync/entity-results?status=skipped (Sync tab)
  treeState: { per_tab: {} }, // per-tab expand + last selection (stable ID)
  editingField: null, // 'synopsis' only — name/type editing was vestigial and removed (UI audit dead-CSS pass)
  editingOriginal: '', // original text when entering edit mode (for escape-to-cancel)
  editingKey: null, // 'journal::entity' identity of the edited proposal — renderContent uses it to preserve live editor text across background re-renders (H3)
  diffViewMode: 'unified', // or 'side-by-side'
  currentSyncJob: null, // {job_id, status}
  syncEventSource: null, // EventSource reference for proper cleanup
  syncEnded: false, // guard: prevent auto-reconnect after 'end' event
  syncReconnects: 0, // consecutive idle-timeout reconnects without live events
  syncPhase: null, // latest sync_phase marker {phase, detail} → startup hint text
  retryReconnects: 0, // same guard for the journal-retry stream
  retryEventSource: null, // EventSource for journal retry SSE
  knownRelationTypes: [], // global cache for autocomplete
  similarTypesSet: new Set(), // union of all similar_types from enrichment
  syncEntities: {}, // key: "journal_name::entity_name" → {name, journal_name, status, error_message}
  syncJournalOrder: [], // ordered array of journal names for rendering group order
  expandedErrors: {}, // key: "journal::entity" → true when the sync error detail is expanded (M18: survives panel re-renders)
  applyInFlight: false, // guard: one slow apply-path action at a time (beginApply/endApply)
  proposalsLoadInFlight: false, // coalescing guard for loadProposals (M1)
  proposalsReloadQueued: false, // trailing reload owed after an overlapping call
};

// Cross-module callbacks wired by main.js at startup. These break the two
// would-be import cycles (review → sync-panel dispatch; actions/sync → main
// refresh orchestration) while keeping the module graph acyclic.
export const hooks = {
  loadProposals: null,
  renderSyncContent: null,
  // sync-stream.js → sync.js callbacks (wired in main.js; keeps the two
  // modules acyclic — see the hooks comment above).
  addJournalGroup: null,
  setBadgeContent: null,
  stopElapsedTimer: null,
  loadSkippedEntities: null,
  loadAppliedJournals: null,
  updateSyncEntityCard: null, // in-place entity-card patch (M18: no full rebuild per SSE event)
  updateSyncPhaseHint: null, // in-place phase-hint text update (M18)
};

// ── Pure selectors ────────────────────────────────────────

export function getPending(list) {
  return list.filter((p) => p.status === 'pending');
}

export function getVisibleIndices(list, tab) {
  if (tab === 'new') {
    return list.reduce((acc, p, i) => {
      if (p.status === 'pending') acc.push(i);
      return acc;
    }, []);
  }
  return list.reduce((acc, p, i) => {
    if (p.status !== 'pending') acc.push(i);
    return acc;
  }, []);
}

export function getJournalGroups(list, visibleIndices) {
  var groups = {};
  var order = [];
  for (var i = 0; i < visibleIndices.length; i++) {
    var idx = visibleIndices[i];
    var p = list[idx];
    var key = p.source_journal || 'Uncategorized';
    if (!groups[key]) {
      groups[key] = [];
      order.push(key);
    }
    groups[key].push(idx);
  }
  return { groups: groups, order: order };
}

// ── State-derived selectors (read `state` directly) ───────

// Ensure the per-tab tree-state entry exists and return it LIVE. On a fresh
// DB (no saved _tree_state) per_tab is {} — without this ensure, callers that
// push into the returned array (toggleJournalGroup, the loadProposals
// auto-expand loops) would mutate a detached [] that is lost on the next
// read, making the first journal-header click a no-op until a reload.
export function ensureTabState(tab) {
  var pt = state.treeState.per_tab[tab];
  if (!pt) {
    pt = state.treeState.per_tab[tab] = { expanded: [], selected_id: null };
  }
  if (!Array.isArray(pt.expanded)) pt.expanded = [];
  return pt;
}

// Live expand array for the current tab — always the same array reference the
// write paths mutate (see ensureTabState); never a detached copy.
export function getCurrentExpanded() {
  return ensureTabState(state.currentTab).expanded;
}

export function getCurrentSelectedId() {
  var pt = state.treeState.per_tab[state.currentTab];
  return pt ? pt.selected_id : null;
}

// Stable server-side ID of the currently selected proposal (R-N1). Every
// proposal route is addressed by proposal_id, never by positional index —
// returns null when nothing is selected or the proposal has no ID.
export function currentProposalId() {
  if (state.selectedIndex === null || state.selectedIndex < 0 || state.selectedIndex >= proposals.length) return null;
  var qp = proposals[state.selectedIndex];
  return qp && qp.proposal_id ? qp.proposal_id : null;
}

// Index of the proposal with this stable ID in the local queue, or -1.
// Post-await writes must locate their target by ID instead of trusting the
// captured index (the array can shift under loadProposals() refreshes, and
// keyboard n/p can move the selection during slow awaits).
export function findProposalIndex(proposalId) {
  for (var i = 0; i < proposals.length; i++) {
    if (proposals[i] && proposals[i].proposal_id === proposalId) return i;
  }
  return -1;
}

// In-flight guard shared by the slow apply paths (approve/synopsis-approve/
// reject/regenerate + batch journal approve): the loading overlay blocks mouse
// but not keyboard, so a/s/r/g re-fire while a request is in flight. The
// first caller wins; later ones get false and must return silently.
export function beginApply() {
  if (state.applyInFlight) return false;
  state.applyInFlight = true;
  return true;
}

export function endApply() {
  state.applyInFlight = false;
}

// Coalescing guard for loadProposals (M1): the first caller wins; calls that
// arrive while a load is in flight set the trailing-reload flag and return
// false. endProposalsLoad() returns true when a trailing reload is owed, so
// an SSE event burst (one proposal_pushed per proposal) costs at most 2
// fetch+render cycles instead of N, and responses can never land out of order.
export function beginProposalsLoad() {
  if (state.proposalsLoadInFlight) {
    state.proposalsReloadQueued = true;
    return false;
  }
  state.proposalsLoadInFlight = true;
  return true;
}

export function endProposalsLoad() {
  state.proposalsLoadInFlight = false;
  if (state.proposalsReloadQueued) {
    state.proposalsReloadQueued = false;
    return true;
  }
  return false;
}

export function applyDefaultExpandState() {
  var expanded = getCurrentExpanded();
  if (state.currentTab === 'new') {
    // Always ensure every journal with a pending proposal is expanded in the NEW tab.
    // This covers both first-load seeding and re-application on tab switches,
    // guaranteeing newly added journal trees begin expanded regardless of which
    // tab you were on when they arrived (via SSE or initial load).
    var visibleIndices = getVisibleIndices(proposals, state.currentTab);
    for (var i = 0; i < visibleIndices.length; i++) {
      var jName = proposals[visibleIndices[i]].source_journal || 'Uncategorized';
      if (expanded.indexOf(jName) === -1) {
        expanded.push(jName);
      }
    }
  }
  // reviewed and sync: stay collapsed — do nothing
}