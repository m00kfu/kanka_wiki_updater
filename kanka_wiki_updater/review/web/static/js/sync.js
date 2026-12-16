// sync.js — Sync tab: pipeline runner, SSE stream lifecycle (typed events),
// applied-changes/revert, skipped entities, error-detail toggles, elapsed timer.
import { apiCall } from './api.js';
import { renderContent } from './review.js';
import { renderSidebar, updateStats } from './tree.js';
import { hideLoading, showCompletionSummary, showLoading, showToast } from './ui.js';
import { escapeAttr, escapeJsHtml } from './util.js';
import { hooks, proposals, state } from './state.js';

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

  var html =
    '<div class="sync-progress-container">' +
    '<div class="sync-header">' +
    '<span class="sync-status-badge ' +
    jobStatus +
    '">' +
    '<span class="badge-dot"></span> ' +
    (jobStatus || 'idle').toUpperCase() +
    '</span>' +
    '<span class="sync-elapsed" id="syncElapsed"></span>' +
    '<span class="sync-count-summary" id="syncCountSummary"></span>' +
    '<button class="btn ' +
    btnClass +
    '" data-action="run-sync">' +
    btnText +
    '</button>' +
    '</div>';

  if (jobStatus === 'idle') {
    html +=
      '<div style="padding:40px 20px;text-align:center;color:var(--text-dim);font-size:13px;">' +
      '<p>Run the sync pipeline to scan journal entries and extract entity updates.</p>' +
      '<p style="margin-top:8px;font-size:12px;">Entities will appear here in real-time as they are processed.</p></div>';
    html += skippedEntitiesSectionHtml();
    html += appliedChangesSectionHtml();
    content.innerHTML = html;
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

    html +=
      '<div class="journal-group">' +
      '<div class="journal-group-header">&#128203; ' +
      escapeJsHtml(journalName) +
      '<span class="group-progress">(' +
      entities.length +
      ' entity' +
      (entities.length !== 1 ? 'ies' : '') +
      ', ' +
      doneCount +
      '/' +
      entities.length +
      ' done)</span>';
    if (hasError) {
      html +=
        ' <button class="btn btn-retry-journal" data-action="retry-journal" data-journal="' +
        escapeAttr(journalName) +
        '" title="Re-run sync for this journal">&#8635; Re-sync</button>';
    }
    html += '</div>' + '<div class="entity-cards">';

    for (var e = 0; e < entities.length; e++) {
      var ent = entities[e];
      var iconMap = { pending: '&#9675;', processing: '&#8635;', done: '&#10003;', skipped: '&#8617;', error: '&#10007;' };
      var icon = iconMap[ent.status] || '&#9675;';

      var errorHtml = '';
      if (ent.error_message) {
        var errId = 'err-' + Math.random().toString(36).substr(2, 8);
        errorHtml =
          '<span class="error-indicator" data-error-id="' +
          errId +
          '" data-action="toggle-error">&#9888;</span>' +
          '<div class="error-detail" id="' +
          errId +
          '" style="display:none;">' +
          escapeJsHtml(ent.error_message) +
          ' <span class="error-close" data-action="close-error" data-err="' +
          escapeAttr(errId) +
          '" style="cursor:pointer;margin-left:8px;color:var(--text-dim);">&#10007;</span>' +
          '</div>';
      }

      html +=
        '<div class="entity-card status-' +
        ent.status +
        '">' +
        '<span class="entity-icon">' +
        icon +
        '</span>' +
        escapeJsHtml(ent.name) +
        errorHtml;

      // Show re-sync button for entities with errors
      if (ent.error_message && ent.status === 'error') {
        html +=
          ' <button class="btn btn-retry-entity" data-action="retry-journal" data-journal="' +
          escapeAttr(journalName) +
          '" title="Re-run sync for this journal">&#8635;</button>';
      }

      html += '</div>';
    }

    html += '</div></div>'; // close entity-cards, journal-group
  }

  // If there are no entities yet but sync is running, show a loading hint
  if (order.length === 0) {
    html += '<div class="sync-empty-hint">Waiting for first entities...</div>';
  }

  html += skippedEntitiesSectionHtml();
  html += appliedChangesSectionHtml();

  html += '</div>'; // close sync-progress-container
  content.innerHTML = html;

  // Update count summary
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

// ── Applied changes / journal revert ───────────────────────

function formatAppliedTimestamp(ts) {
  return (ts || '').replace('T', ' ').slice(0, 16);
}

function appliedChangesSectionHtml() {
  var html = '<div class="applied-changes">' + '<div class="applied-changes-header">&#128220; Applied changes</div>';

  if (!state.appliedJournals) {
    html += '<div class="applied-changes-empty">Loading&hellip;</div></div>';
    return html;
  }
  if (state.appliedJournals.length === 0) {
    html += '<div class="applied-changes-empty">No unreverted changes from any journal.</div></div>';
    return html;
  }

  for (var i = 0; i < state.appliedJournals.length; i++) {
    var j = state.appliedJournals[i];
    var metaParts = [j.change_count + ' change' + (j.change_count !== 1 ? 's' : '')];
    metaParts.push(j.batch_count + ' batch' + (j.batch_count !== 1 ? 'es' : ''));
    if (j.last_applied) metaParts.push('last applied ' + formatAppliedTimestamp(j.last_applied));

    var conflictHtml = '';
    if (j.conflicts && j.conflicts.length > 0) {
      var conflictNames = j.conflicts
        .map(function (c) {
          return c.name;
        })
        .join(', ');
      conflictHtml =
        '<span class="applied-conflict-flag" title="Changed again by a NEWER unreverted journal batch: ' +
        escapeJsHtml(conflictNames) +
        '">&#9888; conflicts</span>';
    }

    var entityPreview = (j.entity_names || []).slice(0, 3).join(', ');
    if ((j.entity_names || []).length > 3) entityPreview += ' \u2026';

    html +=
      '<div class="applied-journal-row">' +
      '<div class="applied-journal-info">' +
      '<div class="applied-journal-title">' +
      escapeJsHtml(j.title || j.journal_key) +
      conflictHtml +
      '</div>' +
      '<div class="applied-journal-meta">' +
      escapeJsHtml(metaParts.join(' \u00b7 ')) +
      '</div>' +
      (entityPreview ? '<div class="applied-journal-entities">' + escapeJsHtml(entityPreview) + '</div>' : '') +
      '</div>' +
      '<button class="btn btn-danger btn-revert-journal" data-action="revert-journal" data-key="' +
      escapeAttr(j.journal_key) +
      '">Revert</button>' +
      '</div>';
  }
  html += '</div>';
  return html;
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

function skippedEntitiesSectionHtml() {
  var html = '<div class="skipped-entities">' + '<div class="skipped-entities-header">&#9193; Skipped entities</div>';

  if (!state.skippedEntities) {
    html += '<div class="skipped-entities-empty">Loading&hellip;</div></div>';
    return html;
  }
  if (state.skippedEntities.length === 0) {
    html += '<div class="skipped-entities-empty">No entities were skipped by the latest syncs.</div></div>';
    return html;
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
    html +=
      '<div class="skipped-journal-group">' + '<div class="skipped-journal-title">' + escapeJsHtml(jn) + '</div>';
    var rows = groups[jn];
    for (var k = 0; k < rows.length; k++) {
      html +=
        '<div class="skipped-entity-row">' +
        '<div class="skipped-entity-info">' +
        '<div class="skipped-entity-name">' +
        escapeJsHtml(rows[k].entity_name) +
        '</div>' +
        '<div class="skipped-entity-meta">skipped ' +
        formatAppliedTimestamp(rows[k].updated_at) +
        '</div>' +
        '</div>' +
        '<button class="btn btn-secondary btn-regen-entity" data-action="regen-skipped" data-journal="' +
        escapeAttr(jn) +
        '" data-entity="' +
        escapeAttr(rows[k].entity_name) +
        '">Regenerate</button>' +
        '</div>';
    }
    html += '</div>';
  }
  html += '</div>';
  return html;
}

export async function regenerateSkippedEntity(journalName, entityName, btn) {
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="btn-spinner"></span>Regenerating\u2026';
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

  showLoading('Reverting journal changes...', 'Restoring Kanka state for: ' + title);
  var result = await apiCall('/api/revert/journal', 'POST', { journal_key: journalKey });
  hideLoading();
  if (!result || result.error) {
    showToast('Revert failed: ' + ((result && result.error) || 'request error'), 'error');
    return;
  }

  var n = (result.results || []).length;
  var fail = result.failed || 0;
  var removed = result.proposals_removed || 0;
  var toast = 'Reverted ' + n + ' change' + (n !== 1 ? 's' : '') + ' from "' + title + '"';
  if (removed) toast += ' \u2014 ' + removed + ' proposal(s) removed; run Sync to re-sync this journal';
  if (fail) {
    showToast(toast + ' (' + fail + ' failed \u2014 see server output)', 'warning');
  } else {
    showToast(toast, 'success');
  }
  if (result.warnings && result.warnings.length) {
    console.warn('Revert warnings:', result.warnings);
  }

  state.appliedJournals = null; // force a fresh fetch
  loadAppliedJournals();
  hooks.loadProposals();
}

// ── Inline error expand/collapse ──────────────────────────

export function toggleErrorDetail(indicator) {
  var errId = indicator.getAttribute('data-error-id');
  var detail = document.getElementById(errId);
  if (detail) {
    detail.style.display = detail.style.display === 'none' ? 'block' : 'none';
  }
}

export function closeErrorDetail(errId) {
  var detail = document.getElementById(errId);
  if (detail) detail.style.display = 'none';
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
      var elapsed = Math.floor((Date.now() - state.currentSyncJob.started_at) / 1000);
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

// ── Journal retry (re-run a single journal through the pipeline) ───────────

export async function retryJournal(journalName) {
  if (!confirm('Re-run sync for "' + journalName + '"?\nThis will re-process all entities in this journal.')) return;

  // Close any existing retry SSE connection
  if (state.retryEventSource) {
    state.retryEventSource.close();
    state.retryEventSource = null;
  }

  showLoading('Re-syncing journal...', 'Processing: ' + journalName);

  var result = await apiCall('/api/sync/retry-journal', 'POST', { journal: journalName });
  if (!result || !result.job_id) {
    hideLoading();
    showToast('Failed to start retry', 'error');
    return;
  }

  // Connect to SSE stream for this retry job
  state.retryReconnects = 0;
  _connectRetryStream(result.job_id);
}

// Cap on consecutive idle-timeout reconnects for the retry stream.
var _RETRY_RECONNECT_LIMIT = 50;

function _connectRetryStream(jobId) {
  state.retryEventSource = new EventSource('/api/sync/output?job_id=' + encodeURIComponent(jobId));

  state.retryEventSource.addEventListener('entity_progress', function (e) {
    state.retryReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data.name || !data.journal_name) return;
    _addJournalGroup(data.journal_name);
    var key = data.journal_name + '::' + data.name;
    state.syncEntities[key] = {
      name: data.name,
      journal_name: data.journal_name,
      status: data.status || 'processing',
      error_message: data.error_message || null,
    };
    _renderSyncContent();
  });

  state.retryEventSource.addEventListener('proposal_pushed', function (e) {
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data.name || !data.type) return;
    // Update proposals list in background
    hooks.loadProposals();
  });

  state.retryEventSource.addEventListener('status_change', function (e) {
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (data.status === 'running') {
      // Update badge in-place
      var header = document.querySelector('.sync-header');
      if (header) {
        var badge = header.querySelector('.sync-status-badge');
        if (badge) {
          badge.className = 'sync-status-badge running';
          badge.innerHTML = '<span class="badge-dot"></span> RUNNING';
        }
      }
    } else if (data.status === 'completed' || data.status === 'error') {
      stopElapsedTimer();
      var header = document.querySelector('.sync-header');
      if (header) {
        var badge = header.querySelector('.sync-status-badge');
        if (badge) {
          badge.className = 'sync-status-badge ' + data.status;
          badge.innerHTML = '<span class="badge-dot"></span> ' + data.status.toUpperCase();
        }
      }
    }
  });

  state.retryEventSource.addEventListener('end', function (e) {
    var endStatus = '';
    try {
      endStatus = (JSON.parse(e.data) || {}).status || '';
    } catch (_) {
      endStatus = '';
    }
    if (endStatus === 'running') {
      // Idle timeout mid-run: reconnect; buffered events replay on reconnect.
      if (state.retryEventSource) {
        state.retryEventSource.close();
        state.retryEventSource = null;
      }
      state.retryReconnects++;
      if (state.retryReconnects <= _RETRY_RECONNECT_LIMIT) {
        setTimeout(function () {
          if (state.retryEventSource) return; // another retry already took over
          _connectRetryStream(jobId);
        }, 300);
      } else {
        _giveUpRetry();
      }
      return;
    }
    _finalizeRetry();
  });

  state.retryEventSource.onerror = function () {
    if (!state.retryEventSource) return;
    // Stream dropped without 'end' (network drop), or a reconnect landed on
    // an already-finished job (the server 404s those). Poll status: finalize
    // if terminal, otherwise try to reconnect.
    state.retryEventSource.close();
    state.retryEventSource = null;
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        var job = _findStatusJob(data, jobId);
        if (job && (job.status === 'completed' || job.status === 'error' || job.status === 'cancelled')) {
          _finalizeRetry();
        } else if (state.retryReconnects <= _RETRY_RECONNECT_LIMIT) {
          state.retryReconnects++;
          setTimeout(function () {
            if (state.retryEventSource) return;
            _connectRetryStream(jobId);
          }, 300);
        } else {
          _giveUpRetry();
        }
      })
      .catch(function () {
        _giveUpRetry();
      });
  };
}

function _finalizeRetry() {
  if (state.retryEventSource) {
    state.retryEventSource.close();
    state.retryEventSource = null;
  }
  hideLoading();
  _renderSyncContent();
  // Refresh proposals from server to pick up any new ones
  hooks.loadProposals();
  showToast('Journal re-sync complete', 'success');
}

function _giveUpRetry() {
  if (state.retryEventSource) {
    state.retryEventSource.close();
    state.retryEventSource = null;
  }
  hideLoading();
  _renderSyncContent();
  showToast('Connection lost during re-sync', 'error');
}

// ── Sync pipeline runner (typed SSE dispatch) ─────────────

function _addJournalGroup(journalName) {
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
      var elapsed = Math.floor((Date.now() - state.currentSyncJob.started_at) / 1000);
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

  // Clear previous sync state
  state.syncEntities = {};
  state.syncJournalOrder = [];

  var result = await apiCall('/api/sync/run', 'POST');
  if (!result || !result.job_id) return;

  state.currentSyncJob = { job_id: result.job_id, status: 'running', started_at: Date.now() };
  startElapsedTimer();
  renderContent();

  // Connect to SSE stream with typed event listeners
  state.syncEnded = false; // fresh run: re-enable onerror handling
  state.syncReconnects = 0; // reset idle-reconnect guard
  _connectSyncStream(result.job_id);
}

// ── Sync SSE stream lifecycle ──────────────────────────────

// Find a job in a /api/sync/status payload by id (falls back to newest job).
function _findStatusJob(data, jobId) {
  if (!data || !Array.isArray(data.jobs)) return null;
  for (var i = 0; i < data.jobs.length; i++) {
    if (data.jobs[i].job_id === jobId) return data.jobs[i];
  }
  return data.jobs.length > 0 ? data.jobs[data.jobs.length - 1] : null;
}

// Cap on consecutive idle-timeout reconnects that deliver no live events —
// beyond this we fall back to status polling instead of reopening streams.
var _SYNC_RECONNECT_LIMIT = 200;

function _connectSyncStream(jobId) {
  state.syncEventSource = new EventSource('/api/sync/output?job_id=' + encodeURIComponent(jobId));

  // Connection error / unexpected close — poll server for actual status.
  // Catches stream closures without an 'end' event (network drop) and
  // reconnects that land on an already-finished job (the server 404s those),
  // preventing the UI from staying stuck in "running" forever.
  state.syncEventSource.onerror = function () {
    if (!state.syncEventSource || state.syncEnded) return; // already cleaned up by _finalizeSync
    if (!state.currentSyncJob || state.currentSyncJob.status !== 'running') return;
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        var job = _findStatusJob(data, state.currentSyncJob.job_id);
        if (!job) return;
        state.currentSyncJob.status = job.status;
        _renderSyncContent();
        if (job.status in { completed: 1, error: 1, cancelled: 1 }) {
          // Job finished while disconnected — finalize so the New tab picks
          // up proposals queued after the drop.
          _finalizeSync(job.status);
        }
      })
      .catch(function () {
        /* best-effort */
      });
  };

  // Entity progress events — entity cards update in real-time
  state.syncEventSource.addEventListener('entity_progress', function (e) {
    state.syncReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data.name || !data.journal_name) return;

    // Track journal group order (first-seen)
    _addJournalGroup(data.journal_name);

    // Update entity state
    var key = data.journal_name + '::' + data.name;
    state.syncEntities[key] = {
      name: data.name,
      journal_name: data.journal_name,
      status: data.status || 'processing',
      error_message: data.error_message || null,
    };

    // Also update matching placeholder in proposals sidebar with real journal name.
    // Run when source_journal is 'Syncing...' OR when it's still a _sync_placeholder
    // (idempotent — won't re-set if already correct).
    for (var pi = 0; pi < proposals.length; pi++) {
      if (!proposals[pi]._sync_placeholder) continue;
      if (proposals[pi].entity_name !== data.name) continue;
      // Only update when the journal differs from what we already have.
      if (proposals[pi].source_journal === data.journal_name) break; // already correct
      proposals[pi].source_journal = data.journal_name;
      break;
    }

    _renderSyncContent();
  });

  // Live proposal insertion — proposals appear in "New" tab as they're queued
  state.syncEventSource.addEventListener('proposal_pushed', function (e) {
    state.syncReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data.name || !data.type) return;

    // Prefer the journal from the SSE event payload (set by Phase 1 backend fix).
    // Fall back to syncEntities lookup (entity_progress events), then 'Syncing...'.
    var realJournal = data.journal || '';
    if (!realJournal) {
      for (var sk in state.syncEntities) {
        if (state.syncEntities[sk]._meta) continue;
        if (state.syncEntities[sk].name === data.name && state.syncEntities[sk].journal_name) {
          realJournal = state.syncEntities[sk].journal_name;
          break;
        }
      }
    }

    // Create a minimal placeholder proposal for sidebar display
    var placeholder = {
      entity_name: data.name,
      source_journal: realJournal || 'Syncing...',
      proposal_type: data.type === 'new_entity' ? 'new_entity' : 'update',
      entity_kind: data.kind || '',
      suggested_type: data.suggested_type || data.kind || '',
      status: 'pending',
      _sync_placeholder: true, // marks this as a live-insert placeholder
    };

    // Avoid duplicate entries for the same entity+journal combo.
    // An entity can appear in multiple journals, each producing a separate
    // proposal — so we deduplicate by (entity_name + source_journal).
    var found = false;
    for (var i2 = 0; i2 < proposals.length; i2++) {
      if (proposals[i2].entity_name === data.name && proposals[i2].source_journal === placeholder.source_journal) {
        if (proposals[i2]._sync_placeholder) {
          // Update existing placeholder with fresh data
          Object.assign(proposals[i2], placeholder);
        }
        found = true;
        break;
      }
    }
    if (!found) {
      proposals.push(placeholder);
      // Auto-expand the journal group in the 'new' tab regardless of which
      // tab is currently active — so when the user switches to 'New', the
      // journal tree is already expanded.
      var jName = placeholder.source_journal || 'Syncing...';
      var newExpanded =
        state.treeState.per_tab.new && Array.isArray(state.treeState.per_tab.new.expanded)
          ? state.treeState.per_tab.new.expanded
          : [];
      if (newExpanded.indexOf(jName) === -1) {
        newExpanded.push(jName);
        // Save directly to the 'new' tab's state
        apiCall('/api/tree-state', 'POST', {
          per_tab: { new: { expanded: newExpanded } },
        }).catch(function () {});
      }
    }

    updateStats();
    renderSidebar();
  });

  // Status change events — sync header badge updates
  state.syncEventSource.addEventListener('status_change', function (e) {
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (data.status) {
      state.syncReconnects = 0; // live event: reset the idle-reconnect guard
      state.currentSyncJob.status = data.status;
      // Always stop the timer on terminal status — guards against the
      // 'end' event not arriving (e.g. dropped connection).
      if (data.status in { completed: 1, error: 1, cancelled: 1 }) {
        stopElapsedTimer();
      }
      // Do NOT call _renderSyncContent() for terminal statuses here.
      // The 'end' event fires after all buffered entity_progress events
      // have been emitted, so we wait until then to re-render with
      // complete data. Just update the badge in-place.
      if (data.status !== 'running') {
        var header = document.querySelector('.sync-header');
        if (header) {
          var badge = header.querySelector('.sync-status-badge');
          if (badge) {
            badge.className = 'sync-status-badge ' + data.status;
            badge.innerHTML = '<span class="badge-dot"></span> ' + data.status.toUpperCase();
          }
        }
      } else {
        _renderSyncContent();
      }
    }
  });

  // Stream end — the payload tells us whether the job is really done or the
  // stream just hit its idle timeout while the job keeps running.
  state.syncEventSource.addEventListener('end', function (e) {
    var endStatus = '';
    try {
      endStatus = (JSON.parse(e.data) || {}).status || '';
    } catch (_) {
      endStatus = '';
    }
    if (endStatus === 'running') {
      // Idle timeout mid-run: reconnect to the same job. Frames emitted
      // during the gap stay in the server-side buffer and replay on the
      // new connection — nothing is lost.
      if (state.syncEventSource) {
        state.syncEventSource.close();
        state.syncEventSource = null;
      }
      state.syncReconnects++;
      if (state.syncReconnects <= _SYNC_RECONNECT_LIMIT) {
        setTimeout(function () {
          if (state.syncEnded || !state.currentSyncJob || state.currentSyncJob.job_id !== jobId) return;
          if (state.currentSyncJob.status !== 'running') return;
          _connectSyncStream(jobId);
        }, 300);
      } else {
        // Guard against a pathological reconnect loop: poll status instead.
        _pollSyncStatusUntilDone(jobId);
      }
      return;
    }
    // Terminal end — or a legacy bare 'end' frame (no payload): finalize.
    _finalizeSync(endStatus || (state.currentSyncJob ? state.currentSyncJob.status : 'completed'));
  });
}

// Poll /api/sync/status every 2 s until the job leaves 'running', then
// finalize. Fallback when SSE reconnects keep hitting idle timeouts.
function _pollSyncStatusUntilDone(jobId) {
  var interval = setInterval(function () {
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        var job = _findStatusJob(data, jobId);
        if (!job || job.status !== 'running') {
          clearInterval(interval);
          _finalizeSync(job ? job.status : 'error');
          return;
        }
        state.currentSyncJob.status = job.status;
        _renderSyncContent();
      })
      .catch(function () {
        /* keep polling */
      });
  }, 2000);
}

// Finalize a sync run: stop stream/timer, show the completion summary, and
// refresh proposals so the New tab shows everything the server recorded.
function _finalizeSync(status) {
  state.syncEnded = true; // MUST be set: blocks onerror reconnection race
  if (state.syncEventSource) {
    // double-check in case close() already nullified it
    state.syncEventSource.close();
    state.syncEventSource = null;
  }
  stopElapsedTimer();
  if (status && state.currentSyncJob) state.currentSyncJob.status = status;
  _renderSyncContent();

  // Show completion summary before refreshing proposals
  var totalEntities = 0,
    doneCount = 0,
    skippedCount = 0,
    errorCount = 0;
  for (var k in state.syncEntities) {
    if (!state.syncEntities[k]._meta && state.syncEntities[k].journal_name) {
      totalEntities++;
      if (state.syncEntities[k].status === 'done') doneCount++;
      else if (state.syncEntities[k].status === 'skipped') skippedCount++;
      else if (state.syncEntities[k].status === 'error') errorCount++;
    }
  }

  showCompletionSummary(totalEntities, doneCount, skippedCount, errorCount, 0);

  // Refresh the persisted skipped-entities panel (Sync tab)
  loadSkippedEntities();

  // Refresh proposals from server to fill in full data
  hooks.loadProposals();
}