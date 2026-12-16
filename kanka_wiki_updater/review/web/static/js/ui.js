// ui.js — toasts, loading overlay, shortcuts dropdown, completion banner,
// sync header indicator.
import { state } from './state.js';
import { makeEl } from './util.js';

// ── Toast notifications ───────────────────────────────────

export function showToast(message, type) {
  var toast = document.getElementById('toast');
  toast.textContent = message;
  toast.className = 'toast toast-' + type + ' show';
  setTimeout(function () {
    toast.classList.remove('show');
  }, 7000);
}

// ── Loading overlay ───────────────────────────────────────

var _loadingRefreshInterval = null;

export function showLoading(message, detail) {
  var overlay = document.getElementById('loadingOverlay');
  var textEl = document.getElementById('loadingText');
  var detailEl = document.getElementById('loadingDetail');
  overlay.classList.add('visible');
  if (textEl) textEl.textContent = message || 'Processing...';
  if (detailEl) detailEl.textContent = detail || '';

  // Auto-refresh the loading status from server while sync is running
  if (_loadingRefreshInterval) clearInterval(_loadingRefreshInterval);
  _loadingRefreshInterval = setInterval(function () {
    fetch('/api/sync/status')
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (data && data.active && data.jobs && data.jobs.length > 0) {
          var job = data.jobs[0];
          var statusText = 'Status: ' + job.status.toUpperCase();
          if (job.output_lines_count > 0) {
            statusText += ' — ' + job.output_lines_count + ' lines';
          }
          if (detailEl) detailEl.textContent = statusText;
        } else {
          clearInterval(_loadingRefreshInterval);
          _loadingRefreshInterval = null;
        }
      })
      .catch(function () {});
  }, 1000);
}

export function hideLoading() {
  var overlay = document.getElementById('loadingOverlay');
  overlay.classList.remove('visible');
  if (_loadingRefreshInterval) {
    clearInterval(_loadingRefreshInterval);
    _loadingRefreshInterval = null;
  }
}

// ── Shortcuts dropdown ────────────────────────────────────

export function toggleShortcuts() {
  var dd = document.getElementById('shortcutsDropdown');
  dd.classList.toggle('visible');
}

export function hideShortcuts() {
  var dd = document.getElementById('shortcutsDropdown');
  if (dd) dd.classList.remove('visible');
}

// ── Completion summary banner ─────────────────────────────

export function showCompletionSummary(total, done, skipped, errors, proposals) {
  var content = document.getElementById('content');
  if (!content || state.currentTab !== 'sync') return;

  var parts = [total + ' entity' + (total !== 1 ? 'ies' : '') + ' processed'];
  if (done > 0) parts.push(done + ' done');
  if (skipped > 0) parts.push(skipped + ' skipped');
  if (errors > 0) parts.push(errors + ' error' + (errors !== 1 ? '' : 's'));

  var banner = makeEl('div', 'sync-summary-banner');
  banner.appendChild(makeEl('span', 'sync-summary-text', '\u2713 Sync complete \u2014 ' + parts.join(', ')));
  var reviewBtn = makeEl('button', 'btn btn-primary', 'Review New Proposals \u2192');
  reviewBtn.dataset.action = 'review-new';
  reviewBtn.style.cssText = 'margin-left:12px;';
  banner.appendChild(reviewBtn);

  var container = content.querySelector('.sync-progress-container');
  if (container) {
    container.insertBefore(banner, container.firstChild);
  } else {
    content.insertBefore(banner, content.firstChild);
  }
}

// ── Background sync indicator (header bar when pipeline runs) ──

export function updateSyncIndicator() {
  var indicator = document.getElementById('syncIndicator');
  if (!indicator) return;
  if (state.currentSyncJob && state.currentSyncJob.status === 'running') {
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
    indicator.style.display = 'flex';
  } else {
    indicator.style.display = 'none';
  }
}