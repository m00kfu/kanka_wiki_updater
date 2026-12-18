// util.js — text + DOM helpers.
//
// The HTML-escape helpers (escapeHtml/escapeJsHtml/escapeAttr) were deleted in
// C3 of the ES-module refactor: every render target now builds DOM nodes and
// assigns text via textContent, so there is no HTML string-injection surface
// left to escape. stripHtml is the one deliberate HTML-parsing survivor (diff
// normalization + proposal text may carry server-provided HTML) — it parses
// via DOMParser, which is inert: no subresource fetches, no script execution.
// isSafeJournalUrl gates journal anchors (https-only).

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

// Strip server-provided HTML down to its text. Parses via DOMParser rather
// than a detached div's innerHTML: a detached div still loads subresources
// (<img src>, iframes, …) and can trigger engine side effects, while a
// DOMParser document is inert — nothing is fetched, executed, or laid out.
export function stripHtml(html) {
  var doc = new DOMParser().parseFromString(String(html == null ? '' : html), 'text/html');
  return (doc.body && doc.body.textContent) || '';
}

// Pure https-only check behind the journal-link anchor builder (R-N2): only
// real https:// URLs become anchors (blocks javascript:/data: URLs).
export function isSafeJournalUrl(url) {
  return Boolean(url) && url.indexOf('https://') === 0;
}

// Human-readable hint for a sync startup/progress phase marker — the
// {phase, detail} object emitted by the backend 'sync_phase' SSE event (or
// the job record's 'phase' field used by the poll fallback).  Returns the
// legacy placeholder text when no phase is known yet.
export function syncPhaseText(phaseState) {
  var phase = phaseState && phaseState.phase;
  var detail = (phaseState && phaseState.detail) || {};
  switch (phase) {
    case 'indexing':
      return 'Building entity index\u2026';
    case 'fetching_journals':
      return detail.since ? 'Fetching journals since ' + detail.since + '\u2026' : 'Fetching journals\u2026';
    case 'discovered':
      var total = typeof detail.total === 'number' ? detail.total : 0;
      return 'Found ' + total + ' journal' + (total !== 1 ? 's' : '') + ' to process\u2026';
    case 'journal':
      if (typeof detail.index === 'number' && typeof detail.total === 'number') {
        return (
          'Processing journal ' +
          detail.index +
          '/' +
          detail.total +
          (detail.name ? ': ' + detail.name : '') +
          '\u2026'
        );
      }
      return detail.name ? 'Processing ' + detail.name + '\u2026' : 'Processing journal\u2026';
    default:
      return 'Waiting for first entities...';
  }
}