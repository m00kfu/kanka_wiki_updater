// dom-stubs.js — MUST be imported BEFORE any frontend module that touches the
// DOM at module-evaluation time (datalists.js builds datalists in a top-level
// IIFE; actions.js pulls it in transitively). Installs permissive
// globalThis.document/window stubs so the pure-logic guard tests can import
// the real actions.js under bun.
//
// getElementById('synopsisEditor') is controlled via setEditorStub(): pass
// { value } to simulate a live editor, null to simulate it being absent.
// Other ids return null by default; stubElements(['toast', ...]) opts ids in
// as stable makeEl() objects so tests can assert what was written to them.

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
    classList: { add() {}, remove() {}, contains() { return false; } },
  };
}

var editorStub = null; // { value } while editing, null when the editor is absent
var extraStubs = {}; // opt-in id -> element, populated via stubElements()

globalThis.document = {
  body: makeEl('body'),
  createElement(tag) { return makeEl(tag); },
  getElementById(id) {
    if (id === 'synopsisEditor') return editorStub;
    if (extraStubs[id]) return extraStubs[id];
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

// Opt-in element stubs: pass element ids (e.g. ['toast']) to get stable
// makeEl() objects back from getElementById so tests can assert on the
// textContent/className the production code writes to them.
export function stubElements(ids) {
  var out = {};
  for (var i = 0; i < ids.length; i++) {
    if (!extraStubs[ids[i]]) extraStubs[ids[i]] = makeEl('div');
    out[ids[i]] = extraStubs[ids[i]];
  }
  return out;
}