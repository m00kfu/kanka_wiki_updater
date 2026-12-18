// sync-stream.js — SSE stream lifecycle for the Sync tab: typed event dispatch,
// idle-timeout reconnects, status-poll fallback, and finalize helpers.
// Split out of sync.js per the audit item 17 module layout (~900 LOC threshold).
// Rendering/timer callbacks are injected via state.js hooks (wired in main.js)
// to keep sync.js and sync-stream.js acyclic.
import { apiCall } from './api.js';
import { renderSidebar, updateStats } from './tree.js';
import { hideLoading, showCompletionSummary, showLoading, showToast, updateLoading } from './ui.js';
import { syncPhaseText } from './util.js';
import { ensureTabState, hooks, proposals, state } from './state.js';
import { loadEntities } from './datalists.js';

// ── Sync SSE stream lifecycle ──────────────────────────────

// Poll-handle tracking (audit item 10 / M4): the fallback pollers store their
// interval handle so every finalize path can kill a stale poller — a poller
// from a cancelled or superseded run must never finalize a newer run.
var _syncPollHandle = null;
var _revertPollHandle = null;

function _clearSyncPoll() {
  if (_syncPollHandle !== null) {
    clearInterval(_syncPollHandle);
    _syncPollHandle = null;
  }
}

function _clearRevertPoll() {
  if (_revertPollHandle !== null) {
    clearInterval(_revertPollHandle);
    _revertPollHandle = null;
  }
}

// Find a job in a /api/sync/status payload by id.  Exact match by default;
// pass allowNewest=true to fall back to the newest job when the searched id
// is gone from the payload.  Only the sync onerror path may do that (its
// fallback keeps best-effort recovery for a job id the UI still tracks);
// the retry and revert paths treat a vanished job record as unrecoverable.
function _findStatusJob(data, jobId, allowNewest) {
  if (!data || !Array.isArray(data.jobs)) return null;
  for (var i = 0; i < data.jobs.length; i++) {
    if (data.jobs[i].job_id === jobId) return data.jobs[i];
  }
  if (allowNewest && data.jobs.length > 0) return data.jobs[data.jobs.length - 1];
  return null;
}

// Cap on consecutive idle-timeout reconnects that deliver no live events —
// beyond this we fall back to status polling instead of reopening streams.
var _SYNC_RECONNECT_LIMIT = 200;

// Patch the sidebar placeholders for an entity whose real journal just became
// known (entity_progress event).  Audit item 19: scan ALL name-matching
// placeholders, not just the first — an entity appearing in two journals keeps
// two placeholders, and stopping at the first match leaves the second stale.
// Only unresolved placeholders (source_journal === 'Syncing...') are corrected;
// resolved placeholders keep their real journal, so an event for journal B can
// never clobber a placeholder already resolved to journal A.  (proposal_pushed
// dedups by name+journal, so at most one 'Syncing...' placeholder exists per
// name in practice; the full scan is defensive regardless.)
export function patchPlaceholderJournals(name, journalName) {
  for (var pi = 0; pi < proposals.length; pi++) {
    if (!proposals[pi]._sync_placeholder) continue;
    if (proposals[pi].entity_name !== name) continue;
    if (proposals[pi].source_journal !== 'Syncing...') continue; // resolved — leave alone
    proposals[pi].source_journal = journalName;
  }
}

export function connectSyncStream(jobId) {
  // Close-before-open (audit item 10 / M2): a previous stream may still be
  // live — e.g. Run clicked in the window between the server's terminal
  // status_change and end frames.  The old stream's 'end' handler would then
  // finalize the NEW run's UI with the old summary.  Also kill any overflow
  // poller from a cancelled run (M4) — same stale-finalize race.
  if (state.syncEventSource) {
    state.syncEventSource.close();
    state.syncEventSource = null;
  }
  _clearSyncPoll();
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
        var job = _findStatusJob(data, state.currentSyncJob.job_id, true); // best-effort newest fallback (M4)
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
    patchPlaceholderJournals(data.name, data.journal_name);

    // M18: patch just this entity's card in place instead of rebuilding the
    // whole panel — keeps scroll position, expanded errors, and siblings.
    hooks.updateSyncEntityCard(data.journal_name, data.name);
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
      // ensureTabState keeps this a LIVE array even on a fresh DB (no saved
      // tree state): a detached fallback would lose the local push while the
      // POST below still persisted a divergent copy.
      var newExpanded = ensureTabState('new').expanded;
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
    // M18: in-place hint text update — phase frames fire during long LLM
    // waits, and a full rebuild there would also lose the scroll position.
    hooks.updateSyncPhaseHint();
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
  _clearSyncPoll(); // one poller at a time — a stale poller must not finalize a newer run (M4)
  _syncPollHandle = setInterval(function () {
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        var job = _findStatusJob(data, jobId);
        if (!job || job.status !== 'running') {
          _clearSyncPoll();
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
  _clearSyncPoll(); // every finalize path kills the overflow poller (M4)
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
  // M22: a sync run can create new Kanka entities (new_entity proposals are
  // applied elsewhere, but entity sets drift) — refresh autocomplete once.
  loadEntities();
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
    // M18: in-place card patch (same incremental path as the main stream).
    hooks.updateSyncEntityCard(data.journal_name, data.name);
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
    } else if (data.status === 'completed' || data.status === 'error' || data.status === 'cancelled') {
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
    var endData = {};
    try {
      endData = JSON.parse(e.data) || {};
    } catch (_) {
      endData = {};
    }
    var endStatus = endData.status || '';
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
    // Terminal end — or a legacy bare 'end' frame (no payload): finalize
    // with the job's real outcome so the toast matches (M3).
    _finalizeRetry(endStatus, endData.error);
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
        if (!job) {
          // Job record gone (evicted/expired) — unrecoverable; give up
          // instead of reconnecting into a 404 loop (M4).
          _giveUpRetry();
        } else if (job.status === 'completed' || job.status === 'error' || job.status === 'cancelled') {
          _finalizeRetry(job.status, job.error);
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

function _finalizeRetry(status, error) {
  if (state.retryEventSource) {
    state.retryEventSource.close();
    state.retryEventSource = null;
  }
  hideLoading();
  hooks.renderSyncContent();
  // Refresh proposals from server to pick up any new ones
  hooks.loadProposals();
  // M22: sync/retry runs never create entities themselves (nothing
  // auto-publishes), but entity sets drift from approvals elsewhere and
  // manual Kanka edits — refresh autocomplete once.
  loadEntities();
  // Terminal-status propagation (M3): the toast must reflect how the job
  // really ended — a bare 'end' frame (legacy, no status) stays a success.
  if (status === 'error') {
    showToast('Journal re-sync failed' + (error ? ': ' + error : ''), 'error');
  } else if (status === 'cancelled') {
    showToast('Journal re-sync cancelled', 'warning');
  } else {
    showToast('Journal re-sync complete', 'success');
  }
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
// (final result dict), plus the generic 'end' frame.  Progress shows on
// the loading overlay's detail line (current entry only); the summary
// toast and panel refresh happen in _finalizeRevert.  Stream state is
// module-level (not per-connection closures) so idle-timeout reconnects
// keep the overlay text intact.

// Cap on consecutive idle-timeout reconnects that deliver no live events
// (same scale as the sync stream — a slow entry with many relation changes
// can exceed the 15 s idle timeout without emitting anything).
var _REVERT_RECONNECT_LIMIT = 200;

var _revertEventSource = null;
var _revertReconnects = 0;
var _revertFinished = false;
var _revertResult = null;
var _revertLastError = '';

// Reset per-revert module state.  Called by revertJournal before starting a
// new stream so a previous run's flags can't suppress the new one.
export function resetRevertUi() {
  _clearRevertPoll(); // kill any overflow poller from a previous revert (M4)
  if (_revertEventSource) {
    _revertEventSource.close();
    _revertEventSource = null;
  }
  _revertReconnects = 0;
  _revertFinished = false;
  _revertResult = null;
  _revertLastError = '';
}

function _finalizeRevert(status) {
  _clearRevertPoll(); // every finalize path kills the overflow poller (M4)
  if (_revertFinished) return;
  _revertFinished = true;
  if (_revertEventSource) {
    _revertEventSource.close();
    _revertEventSource = null;
  }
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
    if (data.phase === 'entry_start') {
      updateLoading(
        undefined,
        'Reverting ' + data.index + '/' + data.total + ': ' + (data.entity_name || '?') + '\u2026'
      );
    } else if (data.phase === 'entry_done') {
      var mark = data.ok === false ? '\u2717' : '\u2713';
      updateLoading(
        undefined,
        'Reverted ' + data.index + '/' + data.total + ' \u2014 ' + (data.entity_name || '?') + ' ' + mark
      );
    }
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
        if (!job) {
          // Job record gone (evicted/expired) — unrecoverable; finalize as
          // error instead of reconnecting into a 404 loop (M4).
          _finalizeRevert('error');
        } else if (job.status === 'completed' || job.status === 'error' || job.status === 'cancelled') {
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
  _clearRevertPoll(); // one poller at a time — a stale poller must not finalize a newer revert (M4)
  _revertPollHandle = setInterval(function () {
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        var job = _findStatusJob(data, jobId);
        if (!job || job.status !== 'running') {
          _clearRevertPoll();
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
