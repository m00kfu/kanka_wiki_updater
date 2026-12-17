// Destructive-action guard tests (bun, UI audit M12/M13): deleteRelation is
// one click away from a live Kanka delete, so it must (a) resolve the
// relation row safely against a refreshed queue instead of dereferencing a
// stale index, and (b) confirm with the row's details before the mutating
// POST. dom-stubs (imported FIRST) install the document stubs before
// actions.js's import chain evaluates; stubElements() opts the toast element
// in so showToast()'s writes are assertable.
import './helpers/dom-stubs.js'; // must precede the module-under-test imports
import { afterEach, beforeEach, describe, expect, test } from 'bun:test';

import { deleteRelation } from '../../kanka_wiki_updater/review/web/static/js/actions.js';
import { stubElements } from './helpers/dom-stubs.js';
import { proposals, state } from '../../kanka_wiki_updater/review/web/static/js/state.js';

// --- stubs -----------------------------------------------------------------

var confirmCalls = [];
var confirmResult = true;
var fetchCalls = [];

var toastEl = null;

function stubGlobals() {
  globalThis.confirm = function (msg) {
    confirmCalls.push(msg);
    return confirmResult;
  };
  globalThis.fetch = async function (url, opts) {
    fetchCalls.push({ url: url, opts: opts });
    // Success shape: apiCall returns await res.json() on res.ok.
    return { ok: true, status: 200, json: async function () { return {}; } };
  };
  // showToast schedules a 7s auto-hide via setTimeout; stub it out so no
  // pending timer lingers after the test (assertions are synchronous).
  globalThis.setTimeout = function () { return 0; };
  toastEl = stubElements(['toast']).toast;
}

function resetStubs() {
  confirmCalls = [];
  confirmResult = true;
  fetchCalls = [];
  proposals.length = 0;
  state.selectedIndex = null;
  toastEl.textContent = '';
  toastEl.className = '';
}

beforeEach(stubGlobals);
afterEach(resetStubs);

function seedOneRelation() {
  proposals.push({
    proposal_id: 'p1',
    entity_name: 'Ada',
    relation_changes: [{ relation: 'friend', target_name: 'Bob' }],
  });
  state.selectedIndex = 0;
}

describe('deleteRelation', () => {
  test('stale index toasts instead of throwing, no confirm, no POST', async () => {
    seedOneRelation();
    // The pane was rendered against a queue snapshot that has since been
    // refreshed to fewer relation_changes — clicking the old row index must
    // not dereference past the end.
    await deleteRelation(5);
    expect(fetchCalls.length).toBe(0);
    expect(confirmCalls.length).toBe(0);
    expect(toastEl.textContent).toContain('This relation no longer exists');
    expect(toastEl.className).toContain('toast-error');
  });

  test('missing relation_changes toasts instead of throwing', async () => {
    proposals.push({ proposal_id: 'p1', entity_name: 'Ada' });
    state.selectedIndex = 0;
    await deleteRelation(0);
    expect(fetchCalls.length).toBe(0);
    expect(toastEl.textContent).toContain('This relation no longer exists');
  });

  test('declined confirm aborts before the POST', async () => {
    seedOneRelation();
    confirmResult = false;
    await deleteRelation(0);
    expect(confirmCalls.length).toBe(1);
    expect(confirmCalls[0]).toBe('Delete relation "Ada -- friend --> Bob"?');
    expect(fetchCalls.length).toBe(0);
  });

  test('confirm text uses the relation owner when present', async () => {
    proposals.push({
      proposal_id: 'p1',
      entity_name: 'Ada',
      relation_changes: [{ relation: 'enemy', target_name: 'Cog', owner_name: 'Bell' }],
    });
    state.selectedIndex = 0;
    confirmResult = false;
    await deleteRelation(0);
    expect(confirmCalls[0]).toBe('Delete relation "Bell -- enemy --> Cog"?');
  });

  test('accepted confirm POSTs the delete with the row details', async () => {
    seedOneRelation();
    confirmResult = true;
    await deleteRelation(0);
    expect(fetchCalls.length).toBe(1);
    expect(fetchCalls[0].url).toBe('/api/proposals/p1/relation');
    expect(fetchCalls[0].opts.method).toBe('POST');
    expect(JSON.parse(fetchCalls[0].opts.body)).toEqual({
      action: 'delete',
      target_name: 'Bob',
    });
  });

  test('no selection toasts and stays silent', async () => {
    // state.selectedIndex defaults to null in resetStubs().
    await deleteRelation(0);
    expect(fetchCalls.length).toBe(0);
    expect(confirmCalls.length).toBe(0);
    expect(toastEl.textContent).toBe('');
  });
});