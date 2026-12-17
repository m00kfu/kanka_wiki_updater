// Pure-selector tests for state.js (bun test). state.js bootstraps from
// window.APP_DATA behind a typeof guard, so importing it under bun (no DOM)
// yields an empty queue and the pure selectors below are testable in isolation.
import { afterEach, describe, expect, test } from 'bun:test';

import {
  beginApply,
  beginProposalsLoad,
  endApply,
  endProposalsLoad,
  ensureTabState,
  findProposalIndex,
  getCurrentExpanded,
  getJournalGroups,
  getPending,
  getVisibleIndices,
  proposals,
  state,
} from '../../kanka_wiki_updater/review/web/static/js/state.js';

const queue = [
  { entity_name: 'A', status: 'pending', source_journal: 'J1' },
  { entity_name: 'B', status: 'applied', source_journal: 'J1' },
  { entity_name: 'C', status: 'pending', source_journal: 'J2' },
  { entity_name: 'D', status: 'rejected' }, // no journal → Uncategorized
];

describe('getPending', () => {
  test('filters to pending proposals', () => {
    expect(getPending(queue).map((p) => p.entity_name)).toEqual(['A', 'C']);
  });

  test('empty list yields empty result', () => {
    expect(getPending([])).toEqual([]);
  });
});

describe('getVisibleIndices', () => {
  test('new tab shows pending indices only', () => {
    expect(getVisibleIndices(queue, 'new')).toEqual([0, 2]);
  });

  test('reviewed tab shows non-pending indices only', () => {
    expect(getVisibleIndices(queue, 'reviewed')).toEqual([1, 3]);
  });

  test('sync tab uses the same non-pending filter as reviewed', () => {
    expect(getVisibleIndices(queue, 'sync')).toEqual([1, 3]);
  });
});

describe('getJournalGroups', () => {
  test('groups by source journal preserving first-seen order', () => {
    const visible = getVisibleIndices(queue, 'new');
    const { groups, order } = getJournalGroups(queue, visible);
    expect(order).toEqual(['J1', 'J2']);
    expect(groups['J1']).toEqual([0]);
    expect(groups['J2']).toEqual([2]);
  });

  test('missing source_journal falls back to Uncategorized', () => {
    const { groups, order } = getJournalGroups(queue, [3]);
    expect(order).toEqual(['Uncategorized']);
    expect(groups['Uncategorized']).toEqual([3]);
  });

  test('empty visible list yields no groups', () => {
    const { groups, order } = getJournalGroups(queue, []);
    expect(order).toEqual([]);
    expect(groups).toEqual({});
  });
});

describe('findProposalIndex', () => {
  // findProposalIndex reads the module-level `proposals` array (no param),
  // so tests mutate the exported array directly and clean up after.
  afterEach(() => {
    proposals.length = 0;
  });

  test('finds the index of a matching proposal_id', () => {
    proposals.push({ proposal_id: 'p-1', entity_name: 'A' });
    proposals.push({ proposal_id: 'p-2', entity_name: 'B' });
    expect(findProposalIndex('p-2')).toBe(1);
  });

  test('returns -1 when the id is absent', () => {
    proposals.push({ proposal_id: 'p-1' });
    expect(findProposalIndex('nope')).toBe(-1);
  });

  test('returns -1 on an empty queue', () => {
    expect(findProposalIndex('p-1')).toBe(-1);
  });

  test('skips falsy entries without throwing', () => {
    proposals.push(undefined);
    proposals.push({ proposal_id: 'p-2' });
    expect(findProposalIndex('p-2')).toBe(1);
  });
});

describe('beginApply/endApply in-flight guard', () => {
  afterEach(() => {
    endApply(); // reset in case a test left the flag held
  });

  test('first beginApply wins; re-entry is refused while held', () => {
    expect(beginApply()).toBe(true);
    expect(state.applyInFlight).toBe(true);
    expect(beginApply()).toBe(false); // keyboard re-fire while in flight
  });

  test('endApply releases the guard so the next caller wins', () => {
    expect(beginApply()).toBe(true);
    endApply();
    expect(state.applyInFlight).toBe(false);
    expect(beginApply()).toBe(true);
    endApply();
    expect(beginApply()).toBe(true);
  });
});

describe('ensureTabState', () => {
  afterEach(() => {
    state.treeState = { per_tab: {} };
    state.currentTab = 'new';
  });

  test('creates the missing per-tab entry and returns it live', () => {
    const pt = ensureTabState('new');
    expect(pt).toEqual({ expanded: [], selected_id: null });
    expect(state.treeState.per_tab['new']).toBe(pt); // stored in state, not detached
    expect(ensureTabState('new')).toBe(pt); // second call: same reference
  });

  test('normalizes a non-array expanded to []', () => {
    state.treeState.per_tab['new'] = { expanded: 'J1', selected_id: null };
    const pt = ensureTabState('new');
    expect(pt.expanded).toEqual([]);
  });

  test('tabs are independent — ensuring one does not create another', () => {
    ensureTabState('reviewed');
    expect(state.treeState.per_tab['reviewed']).toBeDefined();
    expect(state.treeState.per_tab['new']).toBeUndefined();
  });
});

describe('getCurrentExpanded', () => {
  afterEach(() => {
    state.treeState = { per_tab: {} };
    state.currentTab = 'new';
  });

  test('follows state.currentTab', () => {
    state.treeState.per_tab['new'] = { expanded: ['J1'], selected_id: null };
    state.treeState.per_tab['reviewed'] = { expanded: ['J2'], selected_id: null };
    expect(getCurrentExpanded()).toEqual(['J1']);
    state.currentTab = 'reviewed';
    expect(getCurrentExpanded()).toEqual(['J2']);
  });

  test('push persists across calls (regression: detached array on fresh DB)', () => {
    // Fresh DB: per_tab is {} — the old getter returned a detached [] here,
    // so toggleJournalGroup / auto-expand pushes were lost on the next read.
    expect(state.treeState.per_tab['new']).toBeUndefined();
    const expanded = getCurrentExpanded();
    expanded.push('J1');
    expect(getCurrentExpanded()).toEqual(['J1']);
    expect(getCurrentExpanded()).toBe(expanded); // same live reference
  });

  test('preserves an existing entry untouched', () => {
    state.treeState.per_tab['new'] = { expanded: ['J1', 'J2'], selected_id: 'J1::A' };
    const expanded = getCurrentExpanded();
    expect(expanded).toEqual(['J1', 'J2']);
    expect(state.treeState.per_tab['new'].selected_id).toBe('J1::A');
  });
});

describe('beginProposalsLoad/endProposalsLoad coalescing guard (M1)', () => {
  afterEach(() => {
    // reset in case a test left the guard held or a trailing reload queued
    state.proposalsLoadInFlight = false;
    state.proposalsReloadQueued = false;
  });

  test('first beginProposalsLoad wins; re-entry is refused and queues a trailing reload', () => {
    expect(beginProposalsLoad()).toBe(true);
    expect(state.proposalsLoadInFlight).toBe(true);
    expect(state.proposalsReloadQueued).toBe(false);
    // second call while in flight: refused, sets the trailing-reload flag
    expect(beginProposalsLoad()).toBe(false);
    expect(state.proposalsReloadQueued).toBe(true);
  });

  test('endProposalsLoad returns true once (reload owed), then false', () => {
    beginProposalsLoad();
    beginProposalsLoad(); // queue a trailing reload
    expect(state.proposalsReloadQueued).toBe(true);

    expect(endProposalsLoad()).toBe(true); // in-flight cleared, reload owed
    expect(state.proposalsLoadInFlight).toBe(false);
    expect(state.proposalsReloadQueued).toBe(false); // flag consumed

    expect(endProposalsLoad()).toBe(false); // nothing owed anymore
  });

  test('endProposalsLoad returns false when no trailing reload was queued', () => {
    beginProposalsLoad();
    expect(endProposalsLoad()).toBe(false); // no overlapping call → no reload owed
    expect(state.proposalsLoadInFlight).toBe(false);
  });
});