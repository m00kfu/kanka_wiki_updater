// Pure-logic tests for the LCS diff engine (bun test). normalizeDiffLines /
// renderUnifiedDiff / renderSideBySideDiff need a DOM (stripHtml) and are
// covered via the Python suite + manual UI passes.
import { describe, expect, test } from 'bun:test';

import { computeDiff } from '../../kanka_wiki_updater/review/web/static/js/diff.js';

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