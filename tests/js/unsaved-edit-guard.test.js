// Unsaved-edit guard tests (bun, UI audit H3): hasUnsavedEdits /
// confirmDiscardEdits are pure decision helpers. The DOM stubs (helpers/
// dom-stubs.js, imported FIRST so they install before actions.js's import
// chain evaluates datalists.js's top-level IIFE) plus a confirm spy cover
// every DOM interaction; module state (state.js) is reset in afterEach.
import './helpers/dom-stubs.js'; // must precede the module-under-test imports
import { afterEach, describe, expect, test } from 'bun:test';

import { confirmDiscardEdits, hasUnsavedEdits } from '../../kanka_wiki_updater/review/web/static/js/actions.js';
import { setEditorStub } from './helpers/dom-stubs.js';
import { state } from '../../kanka_wiki_updater/review/web/static/js/state.js';

// --- stubs -----------------------------------------------------------------

var confirmCalls = [];
var confirmResult = true;

function stubConfirm() {
  globalThis.confirm = function (msg) {
    confirmCalls.push(msg);
    return confirmResult;
  };
}

function resetStubs() {
  setEditorStub(null);
  confirmCalls = [];
  confirmResult = true;
  state.editingField = null;
  state.editingOriginal = '';
  state.editingKey = null;
}

afterEach(resetStubs);

describe('hasUnsavedEdits', () => {
  test('false when not editing at all', () => {
    stubConfirm();
    setEditorStub({ value: 'typed text' });
    expect(hasUnsavedEdits()).toBe(false);
  });

  test('false when the editor element is missing', () => {
    stubConfirm();
    setEditorStub(null);
    state.editingField = 'synopsis';
    state.editingOriginal = 'original';
    expect(hasUnsavedEdits()).toBe(false);
  });

  test('false when the value still matches editingOriginal', () => {
    stubConfirm();
    state.editingField = 'synopsis';
    state.editingOriginal = 'original text';
    setEditorStub({ value: 'original text' });
    expect(hasUnsavedEdits()).toBe(false);
  });

  test('true once the typed value diverges from editingOriginal', () => {
    stubConfirm();
    state.editingField = 'synopsis';
    state.editingOriginal = 'original text';
    setEditorStub({ value: 'original text + more' });
    expect(hasUnsavedEdits()).toBe(true);
  });
});

describe('confirmDiscardEdits', () => {
  test('proceeds without prompting when not editing', () => {
    stubConfirm();
    expect(confirmDiscardEdits()).toBe(true);
    expect(confirmCalls.length).toBe(0);
  });

  test('proceeds without prompting when the editor is clean', () => {
    stubConfirm();
    state.editingField = 'synopsis';
    state.editingOriginal = 'same';
    setEditorStub({ value: 'same' });
    confirmResult = false; // even a declining confirm must not be consulted
    expect(confirmDiscardEdits()).toBe(true);
    expect(confirmCalls.length).toBe(0);
  });

  test('proceeds when the user confirms the discard (default message)', () => {
    stubConfirm();
    state.editingField = 'synopsis';
    state.editingOriginal = 'original';
    setEditorStub({ value: 'dirty' });
    confirmResult = true;
    expect(confirmDiscardEdits()).toBe(true);
    expect(confirmCalls).toEqual(['Discard unsaved changes?']);
  });

  test('aborts when the user declines the discard', () => {
    stubConfirm();
    state.editingField = 'synopsis';
    state.editingOriginal = 'original';
    setEditorStub({ value: 'dirty' });
    confirmResult = false;
    expect(confirmDiscardEdits()).toBe(false);
    expect(confirmCalls).toEqual(['Discard unsaved changes?']);
  });

  test('passes a custom message through (regenerate wording)', () => {
    stubConfirm();
    state.editingField = 'synopsis';
    state.editingOriginal = 'original';
    setEditorStub({ value: 'dirty' });
    confirmResult = false;
    var msg = 'Regenerating will discard your unsaved edits. Continue?';
    expect(confirmDiscardEdits(msg)).toBe(false);
    expect(confirmCalls).toEqual([msg]);
  });
});