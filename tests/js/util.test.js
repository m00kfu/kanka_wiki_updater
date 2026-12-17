// Pure-logic tests for util.js (bun test). The DOM-based escape helpers are
// covered by the Python suite's template-serving tests + manual UI passes;
// isSafeJournalUrl and syncPhaseText are pure and live here.
import { describe, expect, test } from 'bun:test';

import { isSafeJournalUrl, syncPhaseText } from '../../kanka_wiki_updater/review/web/static/js/util.js';

describe('isSafeJournalUrl', () => {
  test('accepts https:// URLs', () => {
    expect(isSafeJournalUrl('https://app.kanka.io/campaigns/1/journal/42')).toBe(true);
    expect(isSafeJournalUrl('https://example.org/a?b=c#d')).toBe(true);
  });

  test('rejects non-https schemes', () => {
    expect(isSafeJournalUrl('http://app.kanka.io/campaigns/1')).toBe(false);
    expect(isSafeJournalUrl('javascript:alert(1)')).toBe(false);
    expect(isSafeJournalUrl('data:text/html,<script>alert(1)</script>')).toBe(false);
    expect(isSafeJournalUrl('ftp://example.org/x')).toBe(false);
  });

  test('rejects https:// only at position 0', () => {
    expect(isSafeJournalUrl('xhttps://evil.example')).toBe(false);
    expect(isSafeJournalUrl(' redirect https://ok.example')).toBe(false);
  });

  test('rejects empty / nullish values', () => {
    expect(isSafeJournalUrl('')).toBe(false);
    expect(isSafeJournalUrl(null)).toBe(false);
    expect(isSafeJournalUrl(undefined)).toBe(false);
  });
});

describe('syncPhaseText', () => {
  test('falls back to the legacy hint for missing/unknown phases', () => {
    expect(syncPhaseText(null)).toBe('Waiting for first entities...');
    expect(syncPhaseText(undefined)).toBe('Waiting for first entities...');
    expect(syncPhaseText({})).toBe('Waiting for first entities...');
    expect(syncPhaseText({ phase: 'some_future_phase' })).toBe('Waiting for first entities...');
  });

  test('indexing phase', () => {
    expect(syncPhaseText({ phase: 'indexing' })).toBe('Building entity index\u2026');
  });

  test('fetching_journals phase mentions the since cursor when present', () => {
    expect(syncPhaseText({ phase: 'fetching_journals', detail: { since: '2026-01-01T00:00:00' } })).toBe(
      'Fetching journals since 2026-01-01T00:00:00\u2026'
    );
    expect(syncPhaseText({ phase: 'fetching_journals', detail: { since: null } })).toBe('Fetching journals\u2026');
    expect(syncPhaseText({ phase: 'fetching_journals' })).toBe('Fetching journals\u2026');
  });

  test('discovered phase pluralizes and defaults to 0', () => {
    expect(syncPhaseText({ phase: 'discovered', detail: { total: 3 } })).toBe('Found 3 journals to process\u2026');
    expect(syncPhaseText({ phase: 'discovered', detail: { total: 1 } })).toBe('Found 1 journal to process\u2026');
    expect(syncPhaseText({ phase: 'discovered' })).toBe('Found 0 journals to process\u2026');
  });

  test('journal phase shows index/total and name when available', () => {
    expect(syncPhaseText({ phase: 'journal', detail: { index: 2, total: 5, name: 'Session 2' } })).toBe(
      'Processing journal 2/5: Session 2\u2026'
    );
    expect(syncPhaseText({ phase: 'journal', detail: { index: 1, total: 1 } })).toBe('Processing journal 1/1\u2026');
    expect(syncPhaseText({ phase: 'journal', detail: { name: 'Solo Retry' } })).toBe('Processing Solo Retry\u2026');
    expect(syncPhaseText({ phase: 'journal' })).toBe('Processing journal\u2026');
  });
});