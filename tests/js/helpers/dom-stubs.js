// dom-stubs.js — MUST be imported BEFORE any frontend module that touches the
// DOM at module-evaluation time (datalists.js builds datalists in a top-level
// IIFE; actions.js pulls it in transitively). Installs permissive
// globalThis.document/window stubs so the pure-logic guard tests can import
// the real actions.js under bun.
//
// getElementById('synopsisEditor') is controlled via setEditorStub(): pass
// { value } to simulate a live editor, null to simulate it being absent.

function makeEl(tag) {
  return {
    tagName: tag,
    id: '',
    className: '',
    value: '',
    textContent: '',
    innerHTML: '',
    children: [],
    style: {},
    dataset: {},
    appendChild(c) { this.children.push(c); return c; },
    replaceChildren(...cs) { this.children = cs; },
    setAttribute() {},
    getAttribute() { return null; },
    addEventListener() {},
    removeEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
    blur() {},
    remove() {},
  };
}

var editorStub = null; // { value } while editing, null when the editor is absent

globalThis.document = {
  body: makeEl('body'),
  createElement(tag) { return makeEl(tag); },
  getElementById(id) {
    if (id === 'synopsisEditor') return editorStub;
    return null;
  },
  addEventListener() {},
  removeEventListener() {},
  querySelector() { return null; },
  querySelectorAll() { return []; },
};

globalThis.window = globalThis.window || {
  addEventListener() {},
  removeEventListener() {},
};

export function setEditorStub(stub) {
  editorStub = stub;
}