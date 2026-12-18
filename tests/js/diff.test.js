// Pure-logic tests for the LCS diff engine (bun test). normalizeDiffLines /
// renderUnifiedDiff / renderSideBySideDiff need a DOM (stripHtml) and are
// covered via the Python suite + manual UI passes.
import { describe, expect, test } from 'bun:test';

import { computeDiff, groupDiffRows } from '../../kanka_wiki_updater/review/web/static/js/diff.js';

describe('computeDiff', () => {
  test('empty inputs produce no ops', () => {
    expect(computeDiff([], [])).toEqual([]);
  });

  test('identical lines are all keep', () => {
    expect(computeDiff(['a', 'b'], ['a', 'b'])).toEqual([
      { type: 'keep', line: 'a' },
      { type: 'keep', line: 'b' },
    ]);
  });

  test('one added line', () => {
    expect(computeDiff(['a'], ['a', 'b'])).toEqual([
      { type: 'keep', line: 'a' },
      { type: 'add', line: 'b' },
    ]);
  });

  test('one removed line', () => {
    expect(computeDiff(['a', 'b'], ['a'])).toEqual([
      { type: 'keep', line: 'a' },
      { type: 'del', line: 'b' },
    ]);
  });

  test('empty-to-content is all adds', () => {
    expect(computeDiff([], ['a', 'b'])).toEqual([
      { type: 'add', line: 'a' },
      { type: 'add', line: 'b' },
    ]);
  });

  test('content-to-empty is all dels', () => {
    expect(computeDiff(['a', 'b'], [])).toEqual([
      { type: 'del', line: 'a' },
      { type: 'del', line: 'b' },
    ]);
  });

  test('replacement yields del before add at the change point', () => {
    const ops = computeDiff(['a', 'b'], ['a', 'c']);
    expect(ops).toEqual([
      { type: 'keep', line: 'a' },
      { type: 'del', line: 'b' },
      { type: 'add', line: 'c' },
    ]);
  });

  test('unchanged middle lines survive surrounding edits', () => {
    const ops = computeDiff(['one', 'two', 'three'], ['one', 'TWO', 'three']);
    expect(ops.filter((o) => o.type === 'keep').map((o) => o.line)).toEqual(['one', 'three']);
    expect(ops.filter((o) => o.type === 'del').map((o) => o.line)).toEqual(['two']);
    expect(ops.filter((o) => o.type === 'add').map((o) => o.line)).toEqual(['TWO']);
  });

  test('insertion in the middle keeps common prefix/suffix', () => {
    const ops = computeDiff(['x', 'z'], ['x', 'y', 'z']);
    expect(ops.map((o) => `${o.type}:${o.line}`)).toEqual(['keep:x', 'add:y', 'keep:z']);
  });

  test('fully disjoint inputs produce dels then adds', () => {
    const ops = computeDiff(['a', 'b'], ['c', 'd']);
    expect(ops.map((o) => o.type)).toEqual(['del', 'del', 'add', 'add']);
    expect(ops.map((o) => o.line)).toEqual(['a', 'b', 'c', 'd']);
  });
});

describe('groupDiffRows', () => {
  test('keep ops become aligned rows', () => {
    expect(
      groupDiffRows([
        { type: 'keep', line: 'a' },
        { type: 'keep', line: 'b' },
      ]),
    ).toEqual([
      { left: 'a', right: 'a' },
      { left: 'b', right: 'b' },
    ]);
  });

  test('adjacent del+add pair shares a row', () => {
    expect(
      groupDiffRows([
        { type: 'del', line: 'a' },
        { type: 'add', line: 'b' },
      ]),
    ).toEqual([{ left: 'a', right: 'b' }]);
  });

  test('block change zips k-th del with k-th add (issue 22)', () => {
    // del A, del B, add C, add D must align as (A,C), (B,D) — not the old
    // adjacent-only pairing which produced (A,—), (B,C), (—,D).
    expect(
      groupDiffRows([
        { type: 'del', line: 'A' },
        { type: 'del', line: 'B' },
        { type: 'add', line: 'C' },
        { type: 'add', line: 'D' },
      ]),
    ).toEqual([
      { left: 'A', right: 'C' },
      { left: 'B', right: 'D' },
    ]);
  });

  test('del-heavy run pads the right side', () => {
    expect(
      groupDiffRows([
        { type: 'del', line: 'A' },
        { type: 'del', line: 'B' },
        { type: 'add', line: 'C' },
      ]),
    ).toEqual([
      { left: 'A', right: 'C' },
      { left: 'B', right: null },
    ]);
  });

  test('add-heavy run pads the left side', () => {
    expect(
      groupDiffRows([
        { type: 'del', line: 'A' },
        { type: 'add', line: 'B' },
        { type: 'add', line: 'C' },
      ]),
    ).toEqual([
      { left: 'A', right: 'B' },
      { left: null, right: 'C' },
    ]);
  });

  test('pure del and pure add runs pad correctly', () => {
    expect(
      groupDiffRows([
        { type: 'del', line: 'A' },
        { type: 'del', line: 'B' },
      ]),
    ).toEqual([
      { left: 'A', right: null },
      { left: 'B', right: null },
    ]);
    expect(
      groupDiffRows([
        { type: 'add', line: 'B' },
        { type: 'add', line: 'C' },
      ]),
    ).toEqual([
      { left: null, right: 'B' },
      { left: null, right: 'C' },
    ]);
  });

  test('mixed keep + change sequence keeps rows separated per run', () => {
    const ops = computeDiff(['one', 'old1', 'old2', 'three'], ['one', 'new1', 'new2', 'three']);
    expect(groupDiffRows(ops)).toEqual([
      { left: 'one', right: 'one' },
      { left: 'old1', right: 'new1' },
      { left: 'old2', right: 'new2' },
      { left: 'three', right: 'three' },
    ]);
  });

  test('two separate change runs do not merge across keep rows', () => {
    const ops = computeDiff(['a', 'x', 'b', 'y', 'c'], ['a', 'p', 'b', 'q', 'c']);
    expect(groupDiffRows(ops)).toEqual([
      { left: 'a', right: 'a' },
      { left: 'x', right: 'p' },
      { left: 'b', right: 'b' },
      { left: 'y', right: 'q' },
      { left: 'c', right: 'c' },
    ]);
  });

  test('empty ops produce no rows', () => {
    expect(groupDiffRows([])).toEqual([]);
  });
});