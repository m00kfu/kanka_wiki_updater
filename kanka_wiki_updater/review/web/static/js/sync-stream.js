// sync-stream.js — SSE stream lifecycle for the Sync tab: typed event dispatch,
// idle-timeout reconnects, status-poll fallback, and finalize helpers.
// Split out of sync.js per the audit item 17 module layout (~900 LOC threshold).
// Rendering/timer callbacks are injected via state.js hooks (wired in main.js)
// to keep sync.js and sync-stream.js acyclic.
import { apiCall } from './api.js';
import { renderSidebar, updateStats } from './tree.js';
import { hideLoading, showCompletionSummary, showLoading, showToast, updateLoading } from './ui.js';
import { syncPhaseText } from './util.js';
import { hooks, proposals, state } from './state.js';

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

export function connectSyncStream(jobId) {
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
        // Restore the phase hint from the job record — frames already
        // delivered don't replay, so the poll fallback needs its own source.
        if (job.phase) state.syncPhase = job.phase;
        hooks.renderSyncContent();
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
    hooks.addJournalGroup(data.journal_name);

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

    hooks.renderSyncContent();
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
        hooks.stopElapsedTimer();
      }
      // Do NOT call hooks.renderSyncContent() for terminal statuses here.
      // The 'end' event fires after all buffered entity_progress events
      // have been emitted, so we wait until then to re-render with
      // complete data. Just update the badge in-place.
      if (data.status !== 'running') {
        var header = document.querySelector('.sync-header');
        if (header) {
          var badge = header.querySelector('.sync-status-badge');
          if (badge) {
            badge.className = 'sync-status-badge ' + data.status;
            hooks.setBadgeContent(badge, data.status.toUpperCase());
          }
        }
      } else {
        hooks.renderSyncContent();
      }
    }
  });

  // Startup/progress phase events — hint text while no entity cards exist
  // yet (indexing / fetching / discovered / per-journal).  Also drives the
  // badge-area hint re-render so the text updates live.
  state.syncEventSource.addEventListener('sync_phase', function (e) {
    state.syncReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data || !data.phase) return;
    state.syncPhase = { phase: data.phase, detail: data.detail || null };
    hooks.renderSyncContent();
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
          connectSyncStream(jobId);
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
        if (job.phase) state.syncPhase = job.phase; // keep the hint text fresh
        hooks.renderSyncContent();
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
  hooks.stopElapsedTimer();
  if (status && state.currentSyncJob) state.currentSyncJob.status = status;
  hooks.renderSyncContent();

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
  hooks.loadSkippedEntities();

  // Refresh proposals from server to fill in full data
  hooks.loadProposals();
}

// Cap on consecutive idle-timeout reconnects for the retry stream.
var _RETRY_RECONNECT_LIMIT = 50;

export function connectRetryStream(jobId) {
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
    hooks.addJournalGroup(data.journal_name);
    var key = data.journal_name + '::' + data.name;
    state.syncEntities[key] = {
      name: data.name,
      journal_name: data.journal_name,
      status: data.status || 'processing',
      error_message: data.error_message || null,
    };
    hooks.renderSyncContent();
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

  state.retryEventSource.addEventListener('sync_phase', function (e) {
    state.retryReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data || !data.phase) return;
    state.syncPhase = { phase: data.phase, detail: data.detail || null };
    // Retry shows the loading overlay, not the panel hint — update the
    // overlay detail line instead.
    updateLoading(undefined, syncPhaseText(state.syncPhase));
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
          hooks.setBadgeContent(badge, 'RUNNING');
        }
      }
    } else if (data.status === 'completed' || data.status === 'error') {
      hooks.stopElapsedTimer();
      var header = document.querySelector('.sync-header');
      if (header) {
        var badge = header.querySelector('.sync-status-badge');
        if (badge) {
          badge.className = 'sync-status-badge ' + data.status;
          hooks.setBadgeContent(badge, data.status.toUpperCase());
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
          connectRetryStream(jobId);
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
          if (job && job.phase) {
            state.syncPhase = job.phase;
            updateLoading(undefined, syncPhaseText(state.syncPhase));
          }
          state.retryReconnects++;
          setTimeout(function () {
            if (state.retryEventSource) return;
            connectRetryStream(jobId);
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
  hooks.renderSyncContent();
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
  hooks.renderSyncContent();
  showToast('Connection lost during re-sync', 'error');
}

// ── Journal-revert SSE stream lifecycle ──────────────────────
//
// The revert job streams typed frames on the shared /api/sync/output
// endpoint: 'revert_progress' (per-entry start/done), 'revert_result'
// (final result dict), plus the generic 'end' frame.  Progress renders
// inside the loading overlay; the summary toast and panel refresh happen
// in _finalizeRevert.  Progress state is module-level (not per-connection
// closures) so idle-timeout reconnects keep the rendered list intact.

// Cap on consecutive idle-timeout reconnects that deliver no live events
// (same scale as the sync stream — a slow entry with many relation changes
// can exceed the 15 s idle timeout without emitting anything).
var _REVERT_RECONNECT_LIMIT = 200;

var _revertEventSource = null;
var _revertRows = []; // per-entry rows, indexed by payload index-1
var _revertTotal = 0;
var _revertReconnects = 0;
var _revertFinished = false;
var _revertResult = null;
var _revertLastError = '';

// Create (or fetch) the progress list element inside the loading overlay.
function _revertProgressList() {
  var list = document.getElementById('loadingProgressList');
  if (!list) {
    list = document.createElement('div');
    list.id = 'loadingProgressList';
    list.className = 'loading-progress-list';
    var overlay = document.getElementById('loadingOverlay');
    var detail = document.getElementById('loadingDetail');
    if (overlay && detail && detail.nextSibling) overlay.insertBefore(list, detail.nextSibling);
    else if (overlay) overlay.appendChild(list);
  }
  return list;
}

function _renderRevertProgress() {
  var list = _revertProgressList();
  if (!list) return;
  while (list.firstChild) list.removeChild(list.firstChild);
  for (var i = 0; i < _revertRows.length; i++) {
    var r = _revertRows[i];
    if (!r) continue;
    var mark = r.status === 'done' ? '\u2713' : r.status === 'failed' ? '\u2717' : '\u2026';
    var row = document.createElement('div');
    row.className = 'loading-progress-item loading-progress-' + r.status;
    row.textContent = mark + '  ' + r.name + (r.kind ? ' (' + r.kind + ')' : '');
    list.appendChild(row);
  }
  list.scrollTop = list.scrollHeight; // keep the newest entry visible
}

// Reset per-revert module state.  Called by revertJournal before starting a
// new stream so a previous run's flags/rows can't suppress the new one.
export function resetRevertUi() {
  if (_revertEventSource) {
    _revertEventSource.close();
    _revertEventSource = null;
  }
  _revertRows = [];
  _revertTotal = 0;
  _revertReconnects = 0;
  _revertFinished = false;
  _revertResult = null;
  _revertLastError = '';
  var list = document.getElementById('loadingProgressList');
  if (list) list.remove();
}

function _finalizeRevert(status) {
  if (_revertFinished) return;
  _revertFinished = true;
  if (_revertEventSource) {
    _revertEventSource.close();
    _revertEventSource = null;
  }
  var list = document.getElementById('loadingProgressList');
  if (list) list.remove();
  hideLoading();

  if (_revertResult) {
    var n = (_revertResult.results || []).length;
    var fail = _revertResult.failed || 0;
    var removed = _revertResult.proposals_removed || 0;
    var title = _revertResult.title || '';
    var toast = 'Reverted ' + n + ' change' + (n !== 1 ? 's' : '') + (title ? ' from "' + title + '"' : '');
    if (removed) toast += ' \u2014 ' + removed + ' proposal(s) removed; run Sync to re-sync this journal';
    if (fail) {
      showToast(toast + ' (' + fail + ' failed \u2014 see server output)', 'warning');
    } else {
      showToast(toast, 'success');
    }
    if (_revertResult.warnings && _revertResult.warnings.length) {
      console.warn('Revert warnings:', _revertResult.warnings);
    }
  } else if (status === 'completed') {
    showToast('Revert complete', 'success');
  } else {
    showToast('Revert failed' + (_revertLastError ? ': ' + _revertLastError : ''), 'error');
  }

  state.appliedJournals = null; // force a fresh fetch
  hooks.loadAppliedJournals();
  hooks.loadProposals();
}

export function connectRevertStream(jobId) {
  _revertEventSource = new EventSource('/api/sync/output?job_id=' + encodeURIComponent(jobId));

  _revertEventSource.addEventListener('revert_progress', function (e) {
    _revertReconnects = 0; // live event: reset the idle-reconnect guard
    var data;
    try {
      data = JSON.parse(e.data);
    } catch (_) {
      return;
    }
    if (!data || typeof data.index !== 'number' || typeof data.total !== 'number') return;
    _revertTotal = data.total;
    var idx = data.index - 1;
    while (_revertRows.length < idx) _revertRows.push(null); // lost-frame gap guard
    if (data.phase === 'entry_start') {
      _revertRows[idx] = { name: data.entity_name || '?', kind: data.kind || '', status: 'running' };
      updateLoading(
        undefined,
        'Reverting ' + data.index + '/' + data.total + ': ' + (data.entity_name || '?') + '\u2026'
      );
    } else if (data.phase === 'entry_done') {
      _revertRows[idx] = {
        name: data.entity_name || '?',
        kind: data.kind || '',
        status: data.ok === false ? 'failed' : 'done',
      };
      var mark = data.ok === false ? '\u2717' : '\u2713';
      updateLoading(
        undefined,
        'Reverted ' + data.index + '/' + data.total + ' \u2014 ' + (data.entity_name || '?') + ' ' + mark
      );
    } else {
      return;
    }
    _renderRevertProgress();
  });

  _revertEventSource.addEventListener('revert_result', function (e) {
    _revertReconnects = 0;
    try {
      _revertResult = JSON.parse(e.data);
    } catch (_) {
      /* keep whatever we have */
    }
  });

  _revertEventSource.addEventListener('end', function (e) {
    var endStatus = '';
    try {
      var ed = JSON.parse(e.data) || {};
      endStatus = ed.status || '';
      if (ed.error) _revertLastError = ed.error;
    } catch (_) {
      endStatus = '';
    }
    if (endStatus === 'running') {
      // Idle timeout mid-run: reconnect; buffered frames replay on the new
      // connection and module-level state keeps the progress list intact.
      if (_revertEventSource) {
        _revertEventSource.close();
        _revertEventSource = null;
      }
      _revertReconnects++;
      if (_revertReconnects <= _REVERT_RECONNECT_LIMIT) {
        setTimeout(function () {
          if (_revertFinished) return;
          connectRevertStream(jobId);
        }, 300);
      } else {
        _pollRevertStatusUntilDone(jobId);
      }
      return;
    }
    _finalizeRevert(endStatus || 'completed');
  });

  _revertEventSource.onerror = function () {
    if (_revertFinished || !_revertEventSource) return;
    // Stream dropped without 'end' (network drop), or a reconnect landed on
    // an already-finished job (the server 404s those).  Poll status: the
    // job record carries the final result dict as a fallback for a dropped
    // 'revert_result' frame.
    _revertEventSource.close();
    _revertEventSource = null;
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (_revertFinished) return;
        var job = _findStatusJob(data, jobId);
        if (job && (job.status === 'completed' || job.status === 'error' || job.status === 'cancelled')) {
          if (job.result) _revertResult = job.result;
          if (job.error) _revertLastError = job.error;
          _finalizeRevert(job.status);
        } else if (_revertReconnects <= _REVERT_RECONNECT_LIMIT) {
          _revertReconnects++;
          setTimeout(function () {
            if (_revertFinished) return;
            connectRevertStream(jobId);
          }, 300);
        } else {
          _pollRevertStatusUntilDone(jobId);
        }
      })
      .catch(function () {
        if (!_revertFinished) _pollRevertStatusUntilDone(jobId);
      });
  };
}

// Fallback when SSE reconnects keep hitting idle timeouts: poll status
// every 2 s until the job leaves 'running', then finalize from the job
// record (which carries the result dict).
function _pollRevertStatusUntilDone(jobId) {
  var interval = setInterval(function () {
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        var job = _findStatusJob(data, jobId);
        if (!job || job.status !== 'running') {
          clearInterval(interval);
          if (job && job.result) _revertResult = job.result;
          if (job && job.error) _revertLastError = job.error;
          _finalizeRevert(job ? job.status : 'error');
        }
      })
      .catch(function () {
        /* keep polling */
      });
  }, 2000);
}
