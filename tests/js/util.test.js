// Pure-logic tests for util.js (bun test). The DOM-based escape helpers are
// covered by the Python suite's template-serving tests + manual UI passes;
// isSafeJournalUrl is pure and lives here.
import { describe, expect, test } from 'bun:test';

import { isSafeJournalUrl } from '../../kanka_wiki_updater/review/web/static/js/util.js';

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