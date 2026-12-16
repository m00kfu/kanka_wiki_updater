// Pure-selector tests for state.js (bun test). state.js bootstraps from
// window.APP_DATA behind a typeof guard, so importing it under bun (no DOM)
// yields an empty queue and the pure selectors below are testable in isolation.
import { describe, expect, test } from 'bun:test';

import { getJournalGroups, getPending, getVisibleIndices } from '../../kanka_wiki_updater/review/web/static/js/state.js';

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