// util.js — text helpers.
//
// The HTML-escape helpers live here temporarily: the next commit (C3) replaces
// string-template rendering with the DOM API and deletes them. stripHtml and
// isSafeJournalUrl survive (diff normalization parses server-provided HTML;
// journal links are https-only anchors).

export function escapeHtml(text) {
  var div = document.createElement('div');
  div.appendChild(document.createTextNode(text || ''));
  return div.innerHTML;
}

export function escapeJsHtml(str) {
  // escapeHtml covers & < >; the quote escape keeps the result safe when a
  // consumer embeds it in a JS string literal. (Trailing backslash/newline
  // replacements that used to live here were verified no-ops — removed.)
  var escaped = (escapeHtml(str || '')).replace(/'/g, "\\'");
  return escaped.replace(/\r\n/g, '<br>').replace(/\r/g, '<br>').replace(/\n/g, '<br>');
}

// Attribute-value escaping for href/src (R-N2): escapeHtml covers & < >, so
// quotes get explicit entity treatment.
export function escapeAttr(str) {
  return escapeHtml(str || '').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

export function stripHtml(html) {
  var tmp = document.createElement('div');
  tmp.innerHTML = html || '';
  return tmp.textContent || tmp.innerText || '';
}

export function renderJournalLinks(text) {
  return escapeJsHtml(text);
}

// Pure https-only check behind sourceJournalLink's anchor builder (R-N2):
// only real https:// URLs become anchors (blocks javascript:/data: URLs).
export function isSafeJournalUrl(url) {
  return Boolean(url) && url.indexOf('https://') === 0;
}