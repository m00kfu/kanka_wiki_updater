// diff.js — LCS-based line diff + unified/side-by-side renderers.
// Renderers build DOM nodes (C3 of the ES-module refactor) — no HTML strings,
// no escaping surface.
import { appendTextWithBreaks, makeEl, stripHtml } from './util.js';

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
    return makeEl('div', 'empty-diff', 'No changes');
  }

  var frag = document.createDocumentFragment();
  for (var i = 0; i < ops.length; i++) {
    var line;
    if (ops[i].type === 'keep') {
      line = makeEl('div', 'diff-line diff-indent-line');
    } else if (ops[i].type === 'del') {
      line = makeEl('div', 'diff-line diff-del');
    } else {
      line = makeEl('div', 'diff-line diff-add');
    }
    appendTextWithBreaks(line, ops[i].line);
    frag.appendChild(line);
  }
  return frag;
}

export function groupDiffRows(ops) {
  // Group diff ops into side-by-side rows: each row holds at most one old
  // line and one new line. 'keep' ops become aligned rows; every contiguous
  // run of del/add ops is zipped positionally — the k-th del shares a row
  // with the k-th add, padding the shorter side with null. This keeps
  // multi-line block changes (del A, del B, add C, add D) aligned as
  // (A,C), (B,D) instead of pairing unrelated adjacent lines.
  var rows = [];
  var i = 0;
  while (i < ops.length) {
    if (ops[i].type === 'keep') {
      rows.push({ left: ops[i].line, right: ops[i].line });
      i++;
      continue;
    }
    // Collect the whole del/add run, then zip by position.
    var dels = [];
    var adds = [];
    while (i < ops.length && ops[i].type !== 'keep') {
      if (ops[i].type === 'del') dels.push(ops[i].line);
      else adds.push(ops[i].line);
      i++;
    }
    var rowCount = Math.max(dels.length, adds.length);
    for (var k = 0; k < rowCount; k++) {
      rows.push({
        left: k < dels.length ? dels[k] : null,
        right: k < adds.length ? adds[k] : null,
      });
    }
  }
  return rows;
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
    return makeEl('div', 'empty-diff', 'No changes');
  }

  var rows = groupDiffRows(ops);

  var wrap = makeEl('div', 'diff-columns');

  // Left column header + content
  var leftCol = makeEl('div', 'diff-column diff-column-left');
  leftCol.appendChild(makeEl('div', 'diff-col-header', 'Previous'));
  for (var r = 0; r < rows.length; r++) {
    if (rows[r].left !== null) {
      var leftClass = rows[r].right === null || rows[r].left !== rows[r].right ? 'diff-del' : 'diff-keep';
      var leftLine = makeEl('div', 'diff-line ' + leftClass);
      appendTextWithBreaks(leftLine, rows[r].left);
      leftCol.appendChild(leftLine);
    } else {
      leftCol.appendChild(makeEl('div', 'diff-line diff-empty'));
    }
  }
  wrap.appendChild(leftCol);

  // Right column header + content
  var rightCol = makeEl('div', 'diff-column diff-column-right');
  rightCol.appendChild(makeEl('div', 'diff-col-header', 'Proposed'));
  for (var r = 0; r < rows.length; r++) {
    if (rows[r].right !== null) {
      var rightClass = rows[r].left === null || rows[r].left !== rows[r].right ? 'diff-add' : 'diff-keep';
      var rightLine = makeEl('div', 'diff-line ' + rightClass);
      appendTextWithBreaks(rightLine, rows[r].right);
      rightCol.appendChild(rightLine);
    } else {
      rightCol.appendChild(makeEl('div', 'diff-line diff-empty'));
    }
  }
  wrap.appendChild(rightCol);

  return wrap;
}