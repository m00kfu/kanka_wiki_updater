# Plan: refactor `fuzzy_name_matches` into pure helpers with named constants

## Context

Code review flagged `kanka_wiki_updater/core/mentions.py:119-283`: `fuzzy_name_matches` is a ~165-line function doing six distinct jobs, with undocumented magic numbers `0.84`, `0.7`, `4`, and `2`. It needs to be split into pure helpers with named constants — **behavior-preserving refactor only**; the 43 existing tests in `tests/test_core/test_mentions.py` (exact match, first-word fuzzy, compound guards, possessives, plurals, span ownership, three-word compounds, context false-negatives) are the regression harness.

The six jobs currently tangled in one function:
1. Pre-compute exact-match char spans (overlap prevention).
2. Exact-match detection with single-word-in-compound exclusion.
3. First-word fuzzy matching with possessive / plural / min-length guards.
4. Compound "additional name word nearby" check.
5. Context check — whether the matched region extends into another known entity's name.
6. Span-ownership resolution against exact spans (the 0.7 similarity allowance).

Caller check: only production consumer is `sync/ingest_journal.py:114` (`fuzzy_name_matches(strip_html(...), names_by_id)` — no custom threshold); tests call the public signature. Private helpers `_extends_into_known_name` / `_is_likely_plural` are module-level already and tested indirectly; no external imports of internals.

## Approach

**Named constants** (module level, above `fuzzy_name_matches`):

```python
_DEFAULT_FUZZY_THRESHOLD = 0.84   # SequenceMatcher ratio for first-word fuzzy match
_MIN_FUZZY_WORD_LENGTH = 4        # min chars for fuzzy candidates (3-char words are noisy)
_OVERLAP_ALLOWED_RATIO = 0.7      # full-name similarity needed to overlap an exact-owned span
_COMPOUND_MIN_WORDS = 2           # min words for a name to count as compound
_COMPOUND_CONTEXT_PAD = 2         # extra words inspected past a match for context/nearby checks
_PUNCT = '.,!?;:\'"'              # punctuation stripped off text words before comparison
```

The existing `threshold=0.84` parameter becomes `threshold=_DEFAULT_FUZZY_THRESHOLD` (public signature unchanged).

**New pure module-level helpers** (each takes its inputs as parameters, no closures over loop state):

- `_clean_word(word)` — `word.strip(_PUNCT)`; replaces the 6 inline `.strip('.,!?;:\'"')` calls.
- `_build_exact_spans(text_lower, names_by_entity_id)` → `list[tuple[int, int, int]]` — job 1.
- `_find_word_char_pos(text_str, idx)` → int — promoted from the nested closure; the current `words` param is unused inside it, so the signature drops to `(text_str, idx)`.
- `_span_covers_word(spans, char_pos)` → `(bool, eid | None)` — pure, takes `spans` as a parameter.
- `_all_occurrences_in_compounds(exact_pattern, text_lower, word_parts, all_names_lower)` → bool — job 2's single-word exclusion branch (the `all_inside_compounds` loop).
- `_passes_fuzzy_guards(clean_word, first_word, is_compound, threshold)` → bool — job 3: possessive handling, plural-vs-singular check (reusing `_is_likely_plural`), min-length check, and the `SequenceMatcher` ratio comparison.
- `_has_nearby_name_word(words, word_idx, word_parts)` → bool — job 4: compound "additional name word within window" check (window = `len(word_parts) + _COMPOUND_CONTEXT_PAD`).
- `_region_owned_by_other_entity(name_lower, names_by_entity_id, spans, text_lower, words, word_idx)` → bool — job 6: computes the word's char start via `_find_word_char_pos`, checks `_span_covers_word`, and applies the `_OVERLAP_ALLOWED_RATIO` allowance (returns True = "skip this fuzzy match").

`fuzzy_name_matches` becomes a ~45-line orchestrator: lower-case + split, build spans, then per entity: exact match (with `_all_occurrences_in_compounds` guard) → fuzzy loop (guards → nearby-word check → `_extends_into_known_name` context check → ownership check). Control flow (`continue`/`break` semantics) maps 1:1; the docstring stays.

`_extends_into_known_name` gets `_COMPOUND_MIN_WORDS` in its `range(2, ...)` → `range(_COMPOUND_MIN_WORDS, ...)` (same value, named).

## Files to modify

- `kanka_wiki_updater/core/mentions.py` — constants + 8 helpers + slimmed `fuzzy_name_matches`

No caller changes (`sync/ingest_journal.py` untouched); no test changes required — existing 43 tests must pass unchanged. Optional: a few direct unit tests for the new pure helpers (`_build_exact_spans`, `_span_covers_word`, `_passes_fuzzy_guards`) added to `tests/test_core/test_mentions.py` if the refactor leaves any behavior untested by the public API.

## Reuse

- `_extends_into_known_name` (`core/mentions.py:78`) and `_is_likely_plural` (`core/mentions.py:106`) — kept as-is, called by the new helpers.
- `SequenceMatcher`, `re` — already imported.
- `tests/test_core/test_mentions.py` — full behavioral harness.

## Steps

- [x] 1. Add named constants (`_DEFAULT_FUZZY_THRESHOLD`, `_MIN_FUZZY_WORD_LENGTH`, `_OVERLAP_ALLOWED_RATIO`, `_COMPOUND_MIN_WORDS`, `_COMPOUND_CONTEXT_PAD`, `_PUNCT`) and `_clean_word`.
- [x] 2. Extract pure helpers: `_build_exact_spans`, `_find_word_char_pos`, `_span_covers_word`, `_all_occurrences_in_compounds`, `_passes_fuzzy_guards`, `_has_nearby_name_word`, `_region_owned_by_other_entity`.
- [x] 3. Rewrite `fuzzy_name_matches` as the orchestrator calling the helpers (same signature, `threshold=_DEFAULT_FUZZY_THRESHOLD`); apply `_COMPOUND_MIN_WORDS` in `_extends_into_known_name`.
- [x] 4. Run `ruff check .` + `ruff format .`, then `pytest tests/test_core/test_mentions.py -v`, then full `pytest`.

## Verification

- `pytest tests/test_core/test_mentions.py -v` — all 43 existing tests pass **unchanged** (behavior identical).
- `pytest -q` — full suite green (650 passed / 17 skipped baseline).
- `ruff check .` + `ruff format --check .` — clean.
- Manual sanity: `python3 -c "from kanka_wiki_updater.sync.ingest_journal import *"` style import check not needed; the ingest module imports `fuzzy_name_matches` by name which is unchanged.