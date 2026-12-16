// util.js — text + DOM helpers.
//
// The HTML-escape helpers (escapeHtml/escapeJsHtml/escapeAttr) were deleted in
// C3 of the ES-module refactor: every render target now builds DOM nodes and
// assigns text via textContent, so there is no HTML string-injection surface
// left to escape. stripHtml survives (diff normalization parses server-
// provided HTML); isSafeJournalUrl gates journal anchors (https-only).

// Tiny DOM builder: createElement + optional class + optional textContent.
export function makeEl(tag, className, text) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

// Append text to el, splitting on newlines into text nodes + <br> elements —
// the DOM equivalent of the old escapeJsHtml \n → <br> behavior, with zero
// HTML-injection surface (text nodes are never parsed as markup).
export function appendTextWithBreaks(el, text) {
  var parts = String(text == null ? '' : text).split(/\r\n|\r|\n/);
  for (var i = 0; i < parts.length; i++) {
    if (i > 0) el.appendChild(document.createElement('br'));
    if (parts[i]) el.appendChild(document.createTextNode(parts[i]));
  }
}

export function stripHtml(html) {
  var tmp = document.createElement('div');
  tmp.innerHTML = html || '';
  return tmp.textContent || tmp.innerText || '';
}

// Pure https-only check behind the journal-link anchor builder (R-N2): only
// real https:// URLs become anchors (blocks javascript:/data: URLs).
export function isSafeJournalUrl(url) {
  return Boolean(url) && url.indexOf('https://') === 0;
}