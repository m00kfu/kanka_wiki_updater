// sync.js — Sync tab: pipeline runner (SSE stream lifecycle lives in
// sync-stream.js), applied-changes/revert, skipped entities, error-detail
// toggles, elapsed timer.
import { apiCall } from './api.js';
import { renderContent } from './review.js';
import { announce, hideLoading, showLoading, showToast, updateSyncIndicator } from './ui.js';
import { appendTextWithBreaks, makeEl, syncPhaseText } from './util.js';
import { hooks, state } from './state.js';
import { connectRevertStream, connectRetryStream, connectSyncStream, resetRevertUi } from './sync-stream.js';

// Sync status badge: dot + uppercase status text (DOM, no innerHTML).
export function setBadgeContent(badge, statusText) {
  badge.replaceChildren(makeEl('span', 'badge-dot'), document.createTextNode(' ' + statusText));
}

// M18: entity cards are keyed by "journal::entity" (the same key format as
// state.syncEntities) so updateSyncEntityCard can patch a card in place
// without random DOM ids. Error-detail expansion lives in
// state.expandedErrors, keyed the same way, and survives re-renders.
function entityKey(journalName, entityName) {
  return journalName + '::' + entityName;
}

function buildEntityCard(ent, journalName) {
  var key = entityKey(journalName, ent.name);
  var iconMap = { pending: '\u25cb', processing: '\u21bb', done: '\u2713', skipped: '\u21b6', error: '\u2717' };
  var card = makeEl('div', 'entity-card status-' + ent.status);
  card.dataset.key = key;
  card.appendChild(makeEl('span', 'entity-icon', iconMap[ent.status] || '\u25cb'));
  appendTextWithBreaks(card, ent.name);

  if (ent.error_message) {
    // M23: native buttons with accessible labels — the indicator's label and
    // aria-expanded mirror state.expandedErrors[key] (the source of truth
    // that survives re-renders); toggleErrorDetail keeps them in sync.
    var isExpanded = Boolean(state.expandedErrors[key]);
    var indicator = makeEl('button', 'error-indicator', '\u26a0');
    indicator.type = 'button';
    indicator.dataset.action = 'toggle-error';
    indicator.dataset.key = key;
    indicator.setAttribute('aria-label', isExpanded ? 'Hide error details' : 'Show error details');
    indicator.setAttribute('aria-expanded', isExpanded ? 'true' : 'false');
    card.appendChild(indicator);
    var detail = makeEl('div', 'error-detail');
    detail.style.display = isExpanded ? 'block' : 'none';
    appendTextWithBreaks(detail, ent.error_message);
    detail.appendChild(document.createTextNode(' '));
    var closeBtn = makeEl('button', 'error-close', '\u2717');
    closeBtn.type = 'button';
    closeBtn.dataset.action = 'close-error';
    closeBtn.dataset.key = key;
    closeBtn.setAttribute('aria-label', 'Close error details');
    closeBtn.style.cssText = 'cursor:pointer;margin-left:8px;color:var(--text-dim);';
    detail.appendChild(closeBtn);
    card.appendChild(detail);
  }

  // Show re-sync button for entities with errors
  if (ent.error_message && ent.status === 'error') {
    card.appendChild(document.createTextNode(' '));
    var entRetryBtn = makeEl('button', 'btn btn-retry-entity', '\u21bb');
    entRetryBtn.dataset.action = 'retry-journal';
    entRetryBtn.dataset.journal = journalName;
    entRetryBtn.title = 'Re-run sync for this journal';
    card.appendChild(entRetryBtn);
  }

  return card;
}

// M18: full re-renders must not yank the reader's scroll position —
// .sync-progress-container is the scroller (height:100%; overflow-y:auto).
// Capture the old container's scrollTop before the swap and restore it on
// the new container (the browser clamps when the content is shorter).
// Mirrors the sidebar pattern in tree.js.
function replaceContent(content, container) {
  var prev = content.querySelector('.sync-progress-container');
  var prevScrollTop = prev ? prev.scrollTop : 0;
  content.replaceChildren(container);
  container.scrollTop = prevScrollTop;
}

function renderSyncContent(content) {
  if (state.currentTab !== 'sync') return;
  var jobStatus = state.currentSyncJob ? state.currentSyncJob.status : 'idle';

  // Build sync header with status badge and controls
  var btnText, btnClass;
  if (jobStatus === 'running') {
    btnText = 'Cancel Sync';
    btnClass = 'btn-danger';
  } else if (!state.currentSyncJob || jobStatus === 'completed' || jobStatus === 'error') {
    btnText = 'Run Sync';
    btnClass = 'btn-primary';
  } else if (jobStatus === 'cancelled') {
    btnText = 'Re-run Sync';
    btnClass = 'btn-primary';
  } else {
    btnText = 'Restart Sync';
    btnClass = 'btn-primary';
  }

  var container = makeEl('div', 'sync-progress-container');

  var header = makeEl('div', 'sync-header');
  var badge = makeEl('span', 'sync-status-badge ' + jobStatus);
  setBadgeContent(badge, jobStatus || 'idle');
  header.appendChild(badge);
  var elapsedSpan = makeEl('span', 'sync-elapsed');
  elapsedSpan.id = 'syncElapsed';
  header.appendChild(elapsedSpan);
  var countSpan = makeEl('span', 'sync-count-summary');
  countSpan.id = 'syncCountSummary';
  header.appendChild(countSpan);
  var runBtn = makeEl('button', 'btn ' + btnClass, btnText);
  runBtn.dataset.action = 'run-sync';
  header.appendChild(runBtn);
  container.appendChild(header);

  if (jobStatus === 'idle') {
    var idleHint = makeEl('div');
    idleHint.style.cssText = 'padding:40px 20px;text-align:center;color:var(--text-dim);font-size:13px;';
    idleHint.appendChild(makeEl('p', '', 'Run the sync pipeline to scan journal entries and extract entity updates.'));
    var idleHint2 = makeEl('p', '', 'Entities will appear here in real-time as they are processed.');
    idleHint2.style.cssText = 'margin-top:8px;font-size:12px;';
    idleHint.appendChild(idleHint2);
    container.appendChild(idleHint);
    container.appendChild(skippedEntitiesSection());
    container.appendChild(appliedChangesSection());
    replaceContent(content, container);
    return;
  }

  // Render journal groups with entity cards
  var order = state.syncJournalOrder || [];

  // If no explicit order yet, fall back to insertion order from syncEntities
  if (order.length === 0) {
    for (var k in state.syncEntities) {
      if (k.indexOf('::') !== -1 && !state.syncEntities[k]._meta) {
        var jn = state.syncEntities[k].journal_name;
        if (jn && order.indexOf(jn) === -1) order.push(jn);
      }
    }
  }

  for (var g = 0; g < order.length; g++) {
    var journalName = order[g];
    // Collect entities for this journal
    var entities = [];
    for (var k2 in state.syncEntities) {
      if (!state.syncEntities[k2]._meta && state.syncEntities[k2].journal_name === journalName) {
        entities.push(state.syncEntities[k2]);
      }
    }

    var doneCount = 0;
    for (var eIdx = 0; eIdx < entities.length; eIdx++) {
      if (entities[eIdx].status === 'done') doneCount++;
    }

    // Check if any entity in this journal has an error
    var hasError = false;
    for (var eIdx2 = 0; eIdx2 < entities.length; eIdx2++) {
      if (entities[eIdx2].error_message && entities[eIdx2].status === 'error') {
        hasError = true;
        break;
      }
    }

    var journalGroup = makeEl('div', 'journal-group');
    journalGroup.dataset.journal = journalName;
    var groupHeader = makeEl('div', 'journal-group-header');
    groupHeader.appendChild(document.createTextNode('\ud83d\udccb '));
    appendTextWithBreaks(groupHeader, journalName);
    groupHeader.appendChild(
      makeEl(
        'span',
        'group-progress',
        '(' + entities.length + ' entity' + (entities.length !== 1 ? 'ies' : '') + ', ' + doneCount + '/' + entities.length + ' done)',
      ),
    );
    if (hasError) {
      groupHeader.appendChild(document.createTextNode(' '));
      var retryBtn = makeEl('button', 'btn btn-retry-journal', '\u21bb Re-sync');
      retryBtn.dataset.action = 'retry-journal';
      retryBtn.dataset.journal = journalName;
      retryBtn.title = 'Re-run sync for this journal';
      groupHeader.appendChild(retryBtn);
    }
    journalGroup.appendChild(groupHeader);

    var cards = makeEl('div', 'entity-cards');
    for (var e = 0; e < entities.length; e++) {
      cards.appendChild(buildEntityCard(entities[e], journalName));
    }
    journalGroup.appendChild(cards);
    container.appendChild(journalGroup);
  }

  // If there are no entities yet but sync is running, show a loading hint
  // driven by the latest sync_phase marker (falls back to the legacy text).
  if (order.length === 0) {
    container.appendChild(makeEl('div', 'sync-empty-hint', syncPhaseText(state.syncPhase)));
  }

  container.appendChild(skippedEntitiesSection());
  container.appendChild(appliedChangesSection());

  replaceContent(content, container);

  updateCountSummary();
}

// M18: the header count line ("N entities, M done, K skipped") — shared by
// the full render and the in-place entity-card patch.
function updateCountSummary() {
  var totalCount = 0,
    totalDone = 0,
    totalSkipped = 0;
  for (var k3 in state.syncEntities) {
    if (!state.syncEntities[k3]._meta && state.syncEntities[k3].journal_name) {
      totalCount++;
      if (state.syncEntities[k3].status === 'done') totalDone++;
      else if (state.syncEntities[k3].status === 'skipped') totalSkipped++;
    }
  }
  var summaryEl = document.getElementById('syncCountSummary');
  if (summaryEl) {
    var parts = [totalCount + ' entities'];
    if (totalDone > 0) parts.push(totalDone + ' done');
    if (totalSkipped > 0) parts.push(totalSkipped + ' skipped');
    summaryEl.textContent = parts.join(', ');
  }
}

// M18: in-place entity-card patch for entity_progress frames — replaces only
// the changed card, leaving scroll position, expanded errors, and sibling
// cards untouched. Structural changes (first entity of a journal group, or
// the panel not rendered yet) fall back to a full render; those are rare
// next to the per-entity event stream.
export function updateSyncEntityCard(journalName, entityName) {
  if (state.currentTab !== 'sync') return;
  var content = document.getElementById('content');
  if (!content) return;
  var key = entityKey(journalName, entityName);
  var ent = state.syncEntities[key];
  if (!ent) return;

  // Locate the journal group and the existing card in the live DOM.
  var groups = content.querySelectorAll('.journal-group');
  var group = null;
  for (var i = 0; i < groups.length; i++) {
    if (groups[i].dataset.journal === journalName) {
      group = groups[i];
      break;
    }
  }
  var oldCard = null;
  if (group) {
    var cards = group.querySelectorAll('.entity-card');
    for (var c = 0; c < cards.length; c++) {
      if (cards[c].dataset.key === key) {
        oldCard = cards[c];
        break;
      }
    }
  }

  if (!group || !oldCard) {
    renderSyncContent(content); // structural change — full rebuild
    return;
  }

  // Patch the card in place; everything else (and the scroll position) stays.
  oldCard.parentNode.replaceChild(buildEntityCard(ent, journalName), oldCard);

  // Refresh this group's progress count; add the Re-sync header button once
  // the journal shows errors (never removed mid-triage).
  var entities = [];
  for (var k in state.syncEntities) {
    if (!state.syncEntities[k]._meta && state.syncEntities[k].journal_name === journalName) {
      entities.push(state.syncEntities[k]);
    }
  }
  var doneCount = 0;
  for (var d = 0; d < entities.length; d++) {
    if (entities[d].status === 'done') doneCount++;
  }
  var progressEl = group.querySelector('.group-progress');
  if (progressEl) {
    progressEl.textContent =
      '(' + entities.length + ' entity' + (entities.length !== 1 ? 'ies' : '') + ', ' + doneCount + '/' + entities.length + ' done)';
  }
  var hasError = false;
  for (var h = 0; h < entities.length; h++) {
    if (entities[h].error_message && entities[h].status === 'error') {
      hasError = true;
      break;
    }
  }
  var groupHeader = group.querySelector('.journal-group-header');
  if (groupHeader && hasError && !groupHeader.querySelector('.btn-retry-journal')) {
    groupHeader.appendChild(document.createTextNode(' '));
    var retryBtn = makeEl('button', 'btn btn-retry-journal', '\u21bb Re-sync');
    retryBtn.dataset.action = 'retry-journal';
    retryBtn.dataset.journal = journalName;
    retryBtn.title = 'Re-run sync for this journal';
    groupHeader.appendChild(retryBtn);
  }

  updateCountSummary();
}

// M18: in-place phase-hint text update — phase frames fire during long LLM
// waits, and a full rebuild there would also lose the scroll position.
// No-op once entity cards have replaced the hint.
export function updateSyncPhaseHint() {
  var hint = document.querySelector('.sync-empty-hint');
  if (!hint) return; // hint gone (entity cards rendered) — no announcement
  var text = syncPhaseText(state.syncPhase);
  hint.textContent = text;
  announce(text); // M23: coarse phase-level announcement (audit decision 3)
}

// ── Applied changes / journal revert ───────────────────────

function formatAppliedTimestamp(ts) {
  return (ts || '').replace('T', ' ').slice(0, 16);
}

function appliedChangesSection() {
  var section = makeEl('div', 'applied-changes');
  section.appendChild(makeEl('div', 'applied-changes-header', '\ud83d\udcdc Applied changes'));

  if (!state.appliedJournals) {
    section.appendChild(makeEl('div', 'applied-changes-empty', 'Loading\u2026'));
    return section;
  }
  if (state.appliedJournals.length === 0) {
    section.appendChild(makeEl('div', 'applied-changes-empty', 'No unreverted changes from any journal.'));
    return section;
  }

  for (var i = 0; i < state.appliedJournals.length; i++) {
    var j = state.appliedJournals[i];
    var metaParts = [j.change_count + ' change' + (j.change_count !== 1 ? 's' : '')];
    metaParts.push(j.batch_count + ' batch' + (j.batch_count !== 1 ? 'es' : ''));
    if (j.last_applied) metaParts.push('last applied ' + formatAppliedTimestamp(j.last_applied));

    var row = makeEl('div', 'applied-journal-row');
    var info = makeEl('div', 'applied-journal-info');
    var titleDiv = makeEl('div', 'applied-journal-title');
    appendTextWithBreaks(titleDiv, j.title || j.journal_key);
    if (j.conflicts && j.conflicts.length > 0) {
      var conflictNames = j.conflicts
        .map(function (c) {
          return c.name;
        })
        .join(', ');
      var flag = makeEl('span', 'applied-conflict-flag', '\u26a0 conflicts');
      flag.title = 'Changed again by a NEWER unreverted journal batch: ' + conflictNames;
      titleDiv.appendChild(flag);
    }
    info.appendChild(titleDiv);
    info.appendChild(makeEl('div', 'applied-journal-meta', metaParts.join(' \u00b7 ')));

    var entityPreview = (j.entity_names || []).slice(0, 3).join(', ');
    if ((j.entity_names || []).length > 3) entityPreview += ' \u2026';
    if (entityPreview) {
      var entitiesDiv = makeEl('div', 'applied-journal-entities');
      appendTextWithBreaks(entitiesDiv, entityPreview);
      info.appendChild(entitiesDiv);
    }
    row.appendChild(info);

    var revertBtn = makeEl('button', 'btn btn-danger btn-revert-journal', 'Revert');
    revertBtn.dataset.action = 'revert-journal';
    revertBtn.dataset.key = j.journal_key;
    row.appendChild(revertBtn);
    section.appendChild(row);
  }
  return section;
}

export function loadAppliedJournals() {
  apiCall('/api/revert/journals', 'GET').then(function (result) {
    if (!result) return;
    state.appliedJournals = result.journals || [];
    if (state.currentTab === 'sync') _renderSyncContent();
  });
}

// ── Skipped entities / regenerate ───────────────────────

export function loadSkippedEntities() {
  apiCall('/api/sync/entity-results?status=skipped', 'GET').then(function (result) {
    if (!result) return;
    state.skippedEntities = result.results || [];
    if (state.currentTab === 'sync') _renderSyncContent();
  });
}

function skippedEntitiesSection() {
  var section = makeEl('div', 'skipped-entities');
  section.appendChild(makeEl('div', 'skipped-entities-header', '\u23e9 Skipped entities'));

  if (!state.skippedEntities) {
    section.appendChild(makeEl('div', 'skipped-entities-empty', 'Loading\u2026'));
    return section;
  }
  if (state.skippedEntities.length === 0) {
    section.appendChild(makeEl('div', 'skipped-entities-empty', 'No entities were skipped by the latest syncs.'));
    return section;
  }

  // Group by journal (results come newest-first; keep insertion order)
  var groups = {};
  var order = [];
  for (var i = 0; i < state.skippedEntities.length; i++) {
    var r = state.skippedEntities[i];
    if (!groups[r.journal_name]) {
      groups[r.journal_name] = [];
      order.push(r.journal_name);
    }
    groups[r.journal_name].push(r);
  }

  for (var g = 0; g < order.length; g++) {
    var jn = order[g];
    var jGroup = makeEl('div', 'skipped-journal-group');
    var jTitle = makeEl('div', 'skipped-journal-title');
    appendTextWithBreaks(jTitle, jn);
    jGroup.appendChild(jTitle);
    var rows = groups[jn];
    for (var k = 0; k < rows.length; k++) {
      var row = makeEl('div', 'skipped-entity-row');
      var info = makeEl('div', 'skipped-entity-info');
      var nameDiv = makeEl('div', 'skipped-entity-name');
      appendTextWithBreaks(nameDiv, rows[k].entity_name);
      info.appendChild(nameDiv);
      info.appendChild(makeEl('div', 'skipped-entity-meta', 'skipped ' + formatAppliedTimestamp(rows[k].updated_at)));
      row.appendChild(info);
      var regenBtn = makeEl('button', 'btn btn-secondary btn-regen-entity', 'Regenerate');
      regenBtn.dataset.action = 'regen-skipped';
      regenBtn.dataset.journal = jn;
      regenBtn.dataset.entity = rows[k].entity_name;
      row.appendChild(regenBtn);
      jGroup.appendChild(row);
    }
    section.appendChild(jGroup);
  }
  return section;
}

export async function regenerateSkippedEntity(journalName, entityName, btn) {
  if (btn) {
    btn.disabled = true;
    btn.replaceChildren(makeEl('span', 'btn-spinner'), document.createTextNode('Regenerating\u2026'));
  }
  var result = await apiCall('/api/sync/regenerate-entity', 'POST', { journal: journalName, entity: entityName });
  if (!result) {
    _restoreRegenButton(btn);
    return;
  }
  if (result.ok && result.status === 'queued') {
    showToast('Proposal queued for ' + entityName + ' \u2014 see the New tab', 'success');
    loadSkippedEntities();
    hooks.loadProposals();
  } else if (result.ok && result.status === 'skipped') {
    showToast('LLM still sees no meaningful change for ' + entityName, 'warning');
    loadSkippedEntities();
  } else {
    showToast('Regeneration failed: ' + (result.error || 'request error'), 'error');
    _restoreRegenButton(btn);
  }
}

function _restoreRegenButton(btn) {
  if (!btn) return;
  btn.disabled = false;
  btn.textContent = 'Regenerate';
}

export async function revertJournal(journalKey) {
  var j = null;
  if (state.appliedJournals) {
    for (var i = 0; i < state.appliedJournals.length; i++) {
      if (state.appliedJournals[i].journal_key === journalKey) {
        j = state.appliedJournals[i];
        break;
      }
    }
  }
  var title = j ? j.title || j.journal_key : journalKey;

  var msg = 'Revert all changes applied from "' + title + '"?\n\n';
  if (j && j.entity_names && j.entity_names.length) {
    msg += 'Entities affected:\n  - ' + j.entity_names.join('\n  - ') + '\n\n';
  }
  msg += 'Synopsis entries will be restored to their previous version and relation changes undone.';
  msg += '\nThis journal\u0027s proposals will be removed and it will be marked for re-sync \u2014 run Sync to regenerate fresh proposals for it.';
  if (j && j.conflicts && j.conflicts.length > 0) {
    msg +=
      '\n\nWARNING: these entities were changed AGAIN by newer unreverted journal batches:\n  - ' +
      j.conflicts
        .map(function (c) {
          return c.name;
        })
        .join('\n  - ') +
      '\nReverting this journal would overwrite those newer changes.';
  }
  msg += '\n\nThis action cannot be undone from the UI.';
  if (!confirm(msg)) return;

  // Launch the revert as a background job; live per-entry progress renders
  // in the loading overlay via connectRevertStream.  pollStatus=false stops
  // the generic /api/sync/status poller from overwriting our custom detail
  // line with a stale jobs[0] status.
  resetRevertUi();
  showLoading('Reverting journal changes...', 'Restoring Kanka state for: ' + title, false);

  var resp;
  try {
    resp = await fetch('/api/revert/journal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ journal_key: journalKey }),
    });
  } catch (e) {
    hideLoading();
    showToast('Revert failed: ' + e.message, 'error');
    return;
  }
  var data = null;
  try {
    data = await resp.json();
  } catch (_) {
    /* non-JSON error body */
  }
  if (!resp.ok || !data || !data.job_id) {
    hideLoading();
    showToast('Revert failed: ' + ((data && data.error) || 'HTTP ' + resp.status), 'error');
    return;
  }

  // Summary toast, panel refresh, and queue refresh happen in _finalizeRevert
  // when the stream reaches its terminal frame.
  connectRevertStream(data.job_id);
}

// ── Inline error expand/collapse ──────────────────────────
//
// M18: errors are addressed by the deterministic "journal::entity" key
// (dataset.key on the indicator / close button) instead of random DOM ids,
// and the expanded state lives in state.expandedErrors so it survives panel
// re-renders (buildEntityCard reads it when rebuilding a card).

export function toggleErrorDetail(indicator) {
  var card = indicator.closest('.entity-card');
  if (!card) return;
  var detail = card.querySelector('.error-detail');
  if (!detail) return;
  var key = indicator.dataset.key;
  var nowOpen = detail.style.display === 'none';
  detail.style.display = nowOpen ? 'block' : 'none';
  if (nowOpen) state.expandedErrors[key] = true;
  else delete state.expandedErrors[key];
  // M23: keep the button's accessible state in sync with the expanded state.
  indicator.setAttribute('aria-expanded', nowOpen ? 'true' : 'false');
  indicator.setAttribute('aria-label', nowOpen ? 'Hide error details' : 'Show error details');
}

export function closeErrorDetail(key) {
  if (key) delete state.expandedErrors[key];
  // Entity names may contain spaces/quotes — iterate cards by dataset.key
  // rather than building a CSS selector (card count is small; linear scan).
  var cards = document.querySelectorAll('.entity-card');
  for (var i = 0; i < cards.length; i++) {
    if (cards[i].dataset.key === key) {
      var detail = cards[i].querySelector('.error-detail');
      if (detail) detail.style.display = 'none';
      // M23: the close button disappears with the detail — return focus to
      // the card's indicator button so keyboard users don't lose it to body.
      var indicator = cards[i].querySelector('.error-indicator');
      if (indicator) {
        indicator.setAttribute('aria-expanded', 'false');
        indicator.setAttribute('aria-label', 'Show error details');
        indicator.focus();
      }
      break;
    }
  }
}

// ── Elapsed time timer (setInterval, runs continuously) ───

var _elapsedInterval = null;

export function startElapsedTimer() {
  if (_elapsedInterval) return; // already running
  function tick() {
    if (!state.currentSyncJob || !state.currentSyncJob.started_at) {
      clearInterval(_elapsedInterval);
      _elapsedInterval = null;
      return;
    }
    var el = document.getElementById('syncElapsed');
    if (el) {
      // Clamp at 0: reattached jobs use server-clock started_at, which can
      // skew against the client clock on remote setups (audit M17 review).
      var elapsed = Math.max(0, Math.floor((Date.now() - state.currentSyncJob.started_at) / 1000));
      var mins = Math.floor(elapsed / 60);
      var secs = elapsed % 60;
      el.textContent = mins + 'm ' + (secs < 10 ? '0' : '') + secs + 's';
    }
  }
  _elapsedInterval = setInterval(tick, 1000);
}

export function stopElapsedTimer() {
  if (_elapsedInterval) {
    clearInterval(_elapsedInterval);
    _elapsedInterval = null;
  }
}

// ── Journal retry (re-run a single journal through the pipeline; SSE stream lives in sync-stream.js) ───────────
export async function retryJournal(journalName) {
  // Guard (audit item 10 / M7): the main sync may still be running — its
  // stream writes the same state.syncEntities and renders through the same
  // hooks, so two concurrent streams fight over the panel.
  if (state.currentSyncJob && state.currentSyncJob.status === 'running') {
    showToast('A sync is already running — wait for it to finish before re-syncing a journal', 'warning');
    return;
  }
  if (!confirm('Re-run sync for "' + journalName + '"?\nThis will re-process all entities in this journal.')) return;

  // Close any existing retry SSE connection
  if (state.retryEventSource) {
    state.retryEventSource.close();
    state.retryEventSource = null;
  }

  showLoading('Re-syncing journal...', 'Processing: ' + journalName);
  state.syncPhase = null; // fresh retry: phase text starts from the first frame

  var result = await apiCall('/api/sync/retry-journal', 'POST', { journal: journalName });
  if (!result || !result.job_id) {
    hideLoading();
    showToast('Failed to start retry', 'error');
    return;
  }

  // Connect to SSE stream for this retry job
  state.retryReconnects = 0;
  connectRetryStream(result.job_id);
}


// ── Sync pipeline runner (typed SSE dispatch) ─────────────

export function _addJournalGroup(journalName) {
  if (!state.syncEntities['__journal_order__']) {
    state.syncEntities['__journal_order__'] = [];
  }
  var order = state.syncEntities['__journal_order__'];
  if (order.indexOf(journalName) === -1) {
    order.push(journalName);
    state.syncJournalOrder = order.slice(); // snapshot
  }
}

export function _renderSyncContent() {
  renderSyncContent(document.getElementById('content'));

  // Always compute and display current elapsed time after rendering.
  // This covers tab switches (where RAF may have been paused) and any gap
  // between SSE events while waiting for the LLM.
  if (state.currentSyncJob && state.currentSyncJob.started_at) {
    var el = document.getElementById('syncElapsed');
    if (el) {
      var elapsed = Math.max(0, Math.floor((Date.now() - state.currentSyncJob.started_at) / 1000));
      var mins = Math.floor(elapsed / 60);
      var secs = elapsed % 60;
      el.textContent = mins + 'm ' + (secs < 10 ? '0' : '') + secs + 's';
    }
  }
}

export async function runSync() {
  if (state.currentSyncJob && state.currentSyncJob.status === 'running') {
    // Cancel: close EventSource and notify server to stop ingest thread
    if (state.syncEventSource) {
      state.syncEventSource.close();
      state.syncEventSource = null;
    }
    var jobId = state.currentSyncJob.job_id;
    apiCall('/api/sync/cancel?job_id=' + encodeURIComponent(jobId), 'POST').catch(function () {
      /* best-effort */
    });
    stopElapsedTimer();
    // Optimistically mark as cancelled in UI
    state.currentSyncJob.status = 'cancelled';
    _renderSyncContent();
    return;
  }

  var result = await apiCall('/api/sync/run', 'POST');
  if (!result || !result.job_id) return;

  // Clear previous sync state only AFTER the run actually started (M6):
  // on failure the panel keeps the previous run's content instead of going
  // stale-empty on the next re-render.  Ordering within this synchronous
  // block is safe — no event handlers can interleave.
  state.syncEntities = {};
  state.syncJournalOrder = [];
  state.syncPhase = null; // fresh run: no phase until the first sync_phase frame

  state.currentSyncJob = { job_id: result.job_id, status: 'running', started_at: Date.now() };
  startElapsedTimer();
  renderContent();

  // Connect to SSE stream with typed event listeners
  state.syncEnded = false; // fresh run: re-enable onerror handling
  state.syncReconnects = 0; // reset idle-reconnect guard
  connectSyncStream(result.job_id);
}

// M17b: reattach to a still-running job after a page reload. initApp calls
// this fire-and-forget; without it a reload during a sync left the UI
// unaware (no indicator, no stream, no elapsed timer).
//
// Caveat (audit M17): the /api/sync/status job dicts carry no type field, so
// this cannot distinguish a main sync from a running journal-retry job
// (both register with the orchestrator; job ids are 'sync-N' / 'retry-N').
// Adopting either as currentSyncJob is acceptable — retries are short and
// rare, and the replayed SSE frames repopulate the shared sync state.
export async function reattachIfSyncRunning() {
  // Silent probe: apiCall toasts on failure, but a startup status query is a
  // routine background check — swallow errors instead (raw-fetch convention,
  // cf. _batchApproveJournal in actions.js).
  var status = null;
  try {
    var resp = await fetch('/api/sync/status');
    if (resp.ok) status = await resp.json();
  } catch (e) {
    /* server still booting or transient network — nothing to reattach to */
  }
  if (!status || !status.active || !status.jobs) return;
  var running = null;
  for (var i = 0; i < status.jobs.length; i++) {
    if (status.jobs[i].status === 'running') {
      running = status.jobs[i];
      break;
    }
  }
  if (!running) return;

  // started_at is Unix SECONDS server-side (time.time()); the elapsed timer
  // compares against Date.now(), so convert to milliseconds here.
  state.currentSyncJob = {
    job_id: running.job_id,
    status: 'running',
    started_at: (running.started_at || Date.now() / 1000) * 1000,
  };
  state.syncEnded = false; // re-enable onerror handling for the adopted stream
  state.syncReconnects = 0;
  startElapsedTimer();
  connectSyncStream(running.job_id); // close-before-open; server replays buffered frames
  updateSyncIndicator();
}
