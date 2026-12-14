"""Tests for the shared truncation heuristic (core.text_utils)."""

from kanka_wiki_updater.core.text_utils import looks_truncated


class TestLooksTruncated:
    def test_each_truncation_punctuation_flags(self):
        for char in (',', ':', ';', '(', '['):
            assert looks_truncated(f'hello{char}'), f'trailing {char!r} should flag'

    def test_clean_ending_does_not_flag(self):
        assert not looks_truncated('hello.')
        assert not looks_truncated('hello world')
        assert not looks_truncated('multi\nline text')

    def test_empty_and_none_do_not_flag(self):
        assert not looks_truncated('')
        assert not looks_truncated(None)

    def test_whitespace_only_does_not_flag(self):
        assert not looks_truncated('   ')
        assert not looks_truncated('\n\n')

    def test_single_char_draft_never_flags(self):
        # Preserved quirk from the original inline copies: len(text) > 1 guard.
        assert not looks_truncated(',')
        assert not looks_truncated('.')
        assert looks_truncated('a,')

    def test_trailing_whitespace_after_punctuation_still_flags(self):
        assert looks_truncated('hello, ')
        assert looks_truncated('hello,\n')
        assert not looks_truncated('hello. ')

    def test_multiline_text_uses_last_line(self):
        assert looks_truncated('first line.\nsecond line,')
        assert not looks_truncated('first line,\nsecond line.')
