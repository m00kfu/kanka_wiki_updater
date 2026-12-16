// diff.js — LCS-based line diff + unified/side-by-side renderers.
// The renderers still emit escaped HTML strings; C3 converts them to DOM
// builders and deletes the escape helpers from util.js.
import { escapeJsHtml, renderJournalLinks, stripHtml } from './util.js';

export function normalizeDiffLines(text) {
  // Strip HTML and trim each line to avoid false diffs from whitespace
  // differences introduced by <p>, </p>, or other block-level tags.
  var stripped = stripHtml(text || '');
  return stripped.split('\n').map(function (l) {
    return l.trim();
  });
}

export function computeDiff(oldLines, newLines) {
  // Returns array of {type:'keep'|'del'|'add', line: string}
  var m = oldLines.length,
    n = newLines.length;
  if (m === 0 && n === 0) return [];

  // Build LCS table bottom-up
  var dp = [];
  for (var i = 0; i <= m; i++) {
    dp[i] = new Array(n + 1).fill(0);
  }
  for (var i = m - 1; i >= 0; i--) {
    for (var j = n - 1; j >= 0; j--) {
      if (oldLines[i] === newLines[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  // Backtrack to produce operations
  var ops = [];
  var i = 0,
    j = 0;
  while (i < m || j < n) {
    if (i < m && j < n && oldLines[i] === newLines[j]) {
      ops.push({ type: 'keep', line: oldLines[i] });
      i++;
      j++;
    } else if (i < m && (j >= n || dp[i][j] === dp[i + 1][j])) {
      ops.push({ type: 'del', line: oldLines[i] });
      i++;
    } else {
      ops.push({ type: 'add', line: newLines[j] });
      j++;
    }
  }
  return ops;
}

export function renderUnifiedDiff(prevText, newText) {
  var prevLines = normalizeDiffLines(prevText);
  var newLines = normalizeDiffLines(newText);
  var ops = computeDiff(prevLines, newLines);

  // Check if there are actual changes
  var hasChanges = false;
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type !== 'keep') {
      hasChanges = true;
      break;
    }
  }
  if (!hasChanges) {
    return '<div class="empty-diff">No changes</div>';
  }

  var html = '';
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type === 'keep') {
      html += '<div class="diff-line" style="padding-left:20px;color:var(--text-dim)">' + escapeJsHtml(ops[i].line) + '</div>';
    } else if (ops[i].type === 'del') {
      html += '<div class="diff-line diff-del">' + escapeJsHtml(ops[i].line) + '</div>';
    } else {
      html += '<div class="diff-line diff-add">' + renderJournalLinks(ops[i].line) + '</div>';
    }
  }
  return html;
}

export function renderSideBySideDiff(prevText, newText) {
  var prevLines = normalizeDiffLines(prevText);
  var newLines = normalizeDiffLines(newText);
  var ops = computeDiff(prevLines, newLines);

  // Check if there are actual changes
  var hasChanges = false;
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type !== 'keep') {
      hasChanges = true;
      break;
    }
  }
  if (!hasChanges) {
    return '<div class="empty-diff">No changes</div>';
  }

  // Group operations into rows: each row has at most one old-line and one new-line
  var rows = [];
  for (var i = 0; i < ops.length; i++) {
    if (ops[i].type === 'keep') {
      rows.push({ left: ops[i].line, right: ops[i].line });
    } else if (ops[i].type === 'del' && i + 1 < ops.length && ops[i + 1].type === 'add') {
      // Paired change — show old and new on same row
      rows.push({ left: ops[i].line, right: ops[i + 1].line });
      i++;
    } else if (ops[i].type === 'del') {
      rows.push({ left: ops[i].line, right: null });
    } else {
      rows.push({ left: null, right: ops[i].line });
    }
  }

  var html = '<div class="diff-columns">';
  // Left column header + content
  html += '<div class="diff-column diff-column-left"><div class="diff-col-header">Previous</div>';
  for (var r = 0; r < rows.length; r++) {
    if (rows[r].left !== null) {
      var leftClass = rows[r].right === null || rows[r].left !== rows[r].right ? 'diff-del' : 'diff-keep';
      html += '<div class="diff-line ' + leftClass + '">' + escapeJsHtml(rows[r].left) + '</div>';
    } else {
      html += '<div class="diff-line diff-empty"></div>';
    }
  }
  html += '</div>';

  // Right column header + content
  html += '<div class="diff-column diff-column-right"><div class="diff-col-header">Proposed</div>';
  for (var r = 0; r < rows.length; r++) {
    if (rows[r].right !== null) {
      var rightClass = rows[r].left === null || rows[r].left !== rows[r].right ? 'diff-add' : 'diff-keep';
      html += '<div class="diff-line ' + rightClass + '">' + renderJournalLinks(rows[r].right) + '</div>';
    } else {
      html += '<div class="diff-line diff-empty"></div>';
    }
  }
  html += '</div></div>';

  return html;
}