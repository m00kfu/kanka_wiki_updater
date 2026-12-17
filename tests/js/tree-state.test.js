// Tree-state persistence tests (bun): schedule-time capture (M8), immediate
// flush (H5), and server-state merge (H5). fetch is stubbed; the 500 ms
// debounce runs on real timers (tests await it explicitly). Module state
// (pendingSave + timer) survives across tests in one file, so each test
// resets state and flushes in afterEach.
import { afterEach, describe, expect, test } from 'bun:test';

import { applyServerTreeState, flushTreeState, saveTreeState } from '../../kanka_wiki_updater/review/web/static/js/tree.js';
import { ensureTabState, state } from '../../kanka_wiki_updater/review/web/static/js/state.js';

// --- fetch stub -----------------------------------------------------------

var fetchCalls = [];

function stubFetch() {
  fetchCalls = [];
  globalThis.fetch = async function (url, opts) {
    fetchCalls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
    return { ok: true, json: async () => ({ ok: true }) };
  };
}

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

afterEach(async () => {
  await flushTreeState(); // clear any pending save/timer so tests stay isolated
  state.currentTab = 'new';
  state.treeState = { per_tab: {} };
});

describe('saveTreeState — schedule-time capture (M8)', () => {
  test('POST targets the tab active at schedule time, even after a tab switch', async () => {
    stubFetch();
    state.currentTab = 'new';
    ensureTabState('new').expanded.push('J1');
    saveTreeState(); // schedules on 'new'

    state.currentTab = 'reviewed'; // user switches tab inside the debounce window
    ensureTabState('reviewed').expanded.push('J2');

    await wait(600); // let the 500 ms debounce fire

    expect(fetchCalls.length).toBe(1);
    expect(fetchCalls[0].url).toBe('/api/tree-state');
    expect(fetchCalls[0].body.per_tab.new).toEqual({ expanded: ['J1'], selected_id: null });
    expect(fetchCalls[0].body.per_tab.reviewed).toBeUndefined(); // old bug: POST hit the destination tab
  });

  test('captures selected_id at schedule time', async () => {
    stubFetch();
    state.currentTab = 'new';
    ensureTabState('new').selected_id = 'J1::A';
    saveTreeState();
    ensureTabState('new').selected_id = 'J1::B'; // mutate before the timer fires
    await wait(600);
    expect(fetchCalls[0].body.per_tab.new.selected_id).toBe('J1::A');
  });
});

describe('flushTreeState — immediate persistence (H5)', () => {
  test('persists a pending save immediately and cancels the debounce timer', async () => {
    stubFetch();
    state.currentTab = 'new';
    ensureTabState('new').expanded.push('J9');
    saveTreeState();

    await flushTreeState(); // no need to wait for the debounce
    expect(fetchCalls.length).toBe(1);
    expect(fetchCalls[0].body.per_tab.new.expanded).toEqual(['J9']);

    await wait(600); // the cancelled timer must not double-post
    expect(fetchCalls.length).toBe(1);
  });

  test('with nothing pending, is a no-op (no fetch)', async () => {
    stubFetch();
    await flushTreeState();
    expect(fetchCalls.length).toBe(0);
  });
});

describe('applyServerTreeState — merge, not replace (H5)', () => {
  test('merges server tabs; tabs absent from the response keep local entries', () => {
    state.treeState = { per_tab: {} };
    ensureTabState('reviewed').expanded.push('LocalR');
    applyServerTreeState({
      per_tab: { new: { expanded: ['ServerJ'], selected_id: 'ServerJ::X' } },
    });
    expect(state.treeState.per_tab.new).toEqual({ expanded: ['ServerJ'], selected_id: 'ServerJ::X' });
    expect(state.treeState.per_tab.reviewed.expanded).toEqual(['LocalR']);
  });

  test('a pending local save is newer than the server snapshot: keep it', () => {
    state.treeState = { per_tab: {} };
    state.currentTab = 'new';
    ensureTabState('new').expanded.push('LocalJ');
    ensureTabState('new').selected_id = 'LocalJ::A';
    saveTreeState(); // pendingSave scheduled (timer still pending)
    applyServerTreeState({
      per_tab: { new: { expanded: ['ServerJ'], selected_id: 'ServerJ::X' } },
    });
    expect(state.treeState.per_tab.new.expanded).toEqual(['LocalJ']);
    expect(state.treeState.per_tab.new.selected_id).toBe('LocalJ::A');
  });

  test('null response (failed fetch) is a no-op — keep prior state', () => {
    state.treeState = { per_tab: { new: { expanded: ['KeepMe'], selected_id: null } } };
    applyServerTreeState(null);
    expect(state.treeState.per_tab.new.expanded).toEqual(['KeepMe']);
  });
});