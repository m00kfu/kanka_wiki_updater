// sync-stream.js pure-logic tests (bun test). The placeholder-journal
// patcher (audit item 19) operates on the live proposals array shared with
// state.js, so the tests seed that array directly and assert on it after the
// patch. dom-stubs (imported FIRST) cover datalists.js's top-level IIFE and
// any module-eval-time DOM access in sync-stream.js's import chain
// (sync-stream.js → api.js / ui.js / tree.js / datalists.js).
import { afterEach, describe, expect, test } from 'bun:test';

import './helpers/dom-stubs.js'; // must precede the module-under-test imports

import { patchPlaceholderJournals } from '../../kanka_wiki_updater/review/web/static/js/sync-stream.js';
import { proposals } from '../../kanka_wiki_updater/review/web/static/js/state.js';

function seed(items) {
  proposals.length = 0;
  for (const item of items) proposals.push(item);
}

afterEach(() => {
  proposals.length = 0;
});

describe('patchPlaceholderJournals', () => {
  test('resolves an unresolved placeholder to the real journal', () => {
    seed([{ entity_name: 'A', source_journal: 'Syncing...', _sync_placeholder: true }]);
    patchPlaceholderJournals('A', 'Journal One');
    expect(proposals[0].source_journal).toBe('Journal One');
  });

  test('never clobbers a resolved placeholder (item 19)', () => {
    // Entity in two journals: placeholder A already resolved to 'Journal A',
    // placeholder B still 'Syncing...'. An event for journal B must fix B and
    // leave A alone. The old early-break loop matched A first and clobbered it
    // to B instead (and left B stale — both defects in one scenario).
    seed([
      { entity_name: 'E', source_journal: 'Journal A', _sync_placeholder: true },
      { entity_name: 'E', source_journal: 'Syncing...', _sync_placeholder: true },
    ]);
    patchPlaceholderJournals('E', 'Journal B');
    expect(proposals[0].source_journal).toBe('Journal A'); // resolved — untouched
    expect(proposals[1].source_journal).toBe('Journal B'); // fixed
  });

  test('scans past a resolved match to fix a later unresolved one', () => {
    // The loop must not break at the first name match: the unresolved
    // placeholder sits AFTER the resolved one in the array.
    seed([
      { entity_name: 'E', source_journal: 'Journal A', _sync_placeholder: true },
      { entity_name: 'Other', source_journal: 'Syncing...', _sync_placeholder: true },
      { entity_name: 'E', source_journal: 'Syncing...', _sync_placeholder: true },
    ]);
    patchPlaceholderJournals('E', 'Journal B');
    expect(proposals[0].source_journal).toBe('Journal A'); // resolved — untouched
    expect(proposals[1].source_journal).toBe('Syncing...'); // different name — untouched
    expect(proposals[2].source_journal).toBe('Journal B'); // fixed
  });

  test('leaves non-placeholder proposals untouched', () => {
    // A real queued proposal (no _sync_placeholder) keeps its journal even
    // when the name matches.
    seed([{ entity_name: 'A', source_journal: 'Syncing...', status: 'pending' }]);
    patchPlaceholderJournals('A', 'Journal One');
    expect(proposals[0].source_journal).toBe('Syncing...');
  });

  test('name mismatch leaves placeholders untouched', () => {
    seed([{ entity_name: 'B', source_journal: 'Syncing...', _sync_placeholder: true }]);
    patchPlaceholderJournals('A', 'Journal One');
    expect(proposals[0].source_journal).toBe('Syncing...');
  });

  test('empty queue is a no-op', () => {
    seed([]);
    expect(() => patchPlaceholderJournals('A', 'Journal One')).not.toThrow();
    expect(proposals.length).toBe(0);
  });
});