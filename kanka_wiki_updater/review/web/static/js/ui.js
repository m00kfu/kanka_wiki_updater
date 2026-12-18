// ui.js — toasts, loading overlay, shortcuts dropdown, completion banner,
// sync header indicator.
import { state } from './state.js';
import { makeEl } from './util.js';

// ── Screen-reader live region (M23) ────────────────────────

// Persistent SR-only region (#srStatus in index.html): screen readers only
// announce changes inside a region that already exists, so the container is
// never removed/re-inserted. Clear-first re-announces identical messages;
// the set is deferred to the next task tick so the two mutations are distinct
// events (a same-tick clear+set can be coalesced or diffed away by some
// screen readers). Rapid re-entries coalesce onto the latest message.
var _announceTimer = null;

export function announce(message) {
  var region = document.getElementById('srStatus');
  if (!region) return;
  region.textContent = '';
  if (_announceTimer) clearTimeout(_announceTimer);
  var text = message == null ? '' : String(message);
  _announceTimer = setTimeout(function () {
    _announceTimer = null;
    region.textContent = text;
  }, 100);
}

// ── Toast notifications ───────────────────────────────────

// Shared timer handle: a second showToast() call within the 7 s window must
// restart the countdown, not let the first toast hide the new one early.
var _toastTimer = null;

export function showToast(message, type) {
  var toast = document.getElementById('toast');
  toast.textContent = message;
  toast.className = 'toast toast-' + type + ' show';
  if (_toastTimer) clearTimeout(_toastTimer);
  _toastTimer = setTimeout(function () {
    _toastTimer = null;
    toast.classList.remove('show');
  }, 7000);
}

// ── Loading overlay ───────────────────────────────────────

var _loadingRefreshInterval = null;

// Consecutive-failure limit for the status poller: after this many back-to-
// back fetch/parse failures (≈5 s at 1 Hz) we stop polling and surface the
// problem in the overlay detail line instead of freezing silently.
var _POLL_FAILURE_LIMIT = 5;

function _stopLoadingPoller() {
  if (_loadingRefreshInterval) {
    clearInterval(_loadingRefreshInterval);
    _loadingRefreshInterval = null;
  }
}

export function showLoading(message, detail, pollStatus) {
  var overlay = document.getElementById('loadingOverlay');
  var textEl = document.getElementById('loadingText');
  var detailEl = document.getElementById('loadingDetail');
  overlay.classList.add('visible');
  if (textEl) textEl.textContent = message || 'Processing...';
  if (detailEl) detailEl.textContent = detail || '';

  _stopLoadingPoller();

  // pollStatus defaults to true: the generic server-status refresher keeps
  // the detail line current.  Callers that drive their own live updates
  // (e.g. the journal-revert SSE stream) pass false — the generic poller
  // would otherwise overwrite their custom detail text with a stale
  // jobs[0] status.
  if (pollStatus === false) return;

  // Auto-refresh the loading status from server while sync is running
  var pollFailures = 0;
  _loadingRefreshInterval = setInterval(function () {
    fetch('/api/sync/status')
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (data) {
        pollFailures = 0;
        if (data && data.active && data.jobs && data.jobs.length > 0) {
          var job = data.jobs[0];
          // Guard: a malformed job without a status must not throw every
          // tick (the old job.status.toUpperCase() did, and the empty catch
          // froze the detail line silently).
          var status = job.status ? String(job.status) : '';
          var statusText = 'Status: ' + (status ? status.toUpperCase() : 'unknown');
          if (job.output_lines_count > 0) {
            statusText += ' — ' + job.output_lines_count + ' lines';
          }
          // Guard: setting an unchanged string still fires a mutation event
          // inside the role="status" overlay → redundant SR announcements.
          if (detailEl && detailEl.textContent !== statusText) detailEl.textContent = statusText;
        } else {
          _stopLoadingPoller();
        }
      })
      .catch(function () {
        // Surface repeated failures: stop polling and say so in the detail
        // line. The overlay itself stays up — callers own hideLoading().
        pollFailures++;
        if (pollFailures >= _POLL_FAILURE_LIMIT) {
          _stopLoadingPoller();
          if (detailEl) detailEl.textContent = 'Status unavailable — polling stopped after repeated failures';
        }
      });
  }, 1000);
}

export function hideLoading() {
  var overlay = document.getElementById('loadingOverlay');
  overlay.classList.remove('visible');
  _stopLoadingPoller();
}

// Update the overlay text in place — used by streams that render their own
// progress (e.g. the journal-revert overlay list).  No-op when the overlay
// isn't visible, so a late stream event can't resurrect hidden text.
export function updateLoading(message, detail) {
  var overlay = document.getElementById('loadingOverlay');
  if (!overlay || !overlay.classList.contains('visible')) return;
  var textEl = document.getElementById('loadingText');
  var detailEl = document.getElementById('loadingDetail');
  if (textEl && message !== undefined) textEl.textContent = message;
  if (detailEl && detail !== undefined) detailEl.textContent = detail;
}

// ── Shortcuts dropdown ────────────────────────────────────

export function toggleShortcuts() {
  var dd = document.getElementById('shortcutsDropdown');
  dd.classList.toggle('visible');
  // M23: mirror the open state on the toggle button for AT. The dropdown
  // holds no focusable content, so focus stays on the toggle (no trap).
  var btn = document.getElementById('shortcutToggle');
  if (btn) btn.setAttribute('aria-expanded', dd.classList.contains('visible') ? 'true' : 'false');
}

export function hideShortcuts() {
  var dd = document.getElementById('shortcutsDropdown');
  if (dd) dd.classList.remove('visible');
  var btn = document.getElementById('shortcutToggle');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

// ── Completion summary banner ─────────────────────────────

export function showCompletionSummary(total, done, skipped, errors, proposals) {
  var content = document.getElementById('content');
  if (!content || state.currentTab !== 'sync') return;

  var parts = [(total === 1 ? total + ' entity' : total + ' entities') + ' processed'];
  if (done > 0) parts.push(done + ' done');
  if (skipped > 0) parts.push(skipped + ' skipped');
  if (errors > 0) parts.push(errors + ' error' + (errors === 1 ? '' : 's'));

  var summaryText = 'Sync complete \u2014 ' + parts.join(', ');
  var banner = makeEl('div', 'sync-summary-banner');
  banner.appendChild(makeEl('span', 'sync-summary-text', '\u2713 ' + summaryText));
  var reviewBtn = makeEl('button', 'btn btn-primary btn-sm-gap', 'Review New Proposals \u2192');
  reviewBtn.dataset.action = 'review-new';
  banner.appendChild(reviewBtn);

  var container = content.querySelector('.sync-progress-container');
  if (container) {
    container.insertBefore(banner, container.firstChild);
  } else {
    content.insertBefore(banner, content.firstChild);
  }
  announce(summaryText); // M23: coarse completion announcement (audit decision 3)
}

// ── Background sync indicator (header bar when pipeline runs) ──

export function updateSyncIndicator() {
  var indicator = document.getElementById('syncIndicator');
  if (!indicator) return;
  var running = !!(state.currentSyncJob && state.currentSyncJob.status === 'running');
  if (running) {
    var statusText = 'Sync: Running';
    // Count entities in sync state for the header bar
    var entityCount = 0;
    for (var k4 in state.syncEntities) {
      if (!state.syncEntities[k4]._meta && state.syncEntities[k4].journal_name) entityCount++;
    }
    if (entityCount > 0) {
      statusText += ' — ' + entityCount + ' entities';
    }
    document.getElementById('syncIndicatorText').textContent = statusText;
  }
  indicator.classList.toggle('visible', running);
}