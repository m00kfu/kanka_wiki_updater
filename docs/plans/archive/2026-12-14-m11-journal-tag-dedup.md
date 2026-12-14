# M11 — Dedup journal-tag parsing and the truncation heuristic

Audit item: `.docs/maintainability-audit-2026-12-12.md` §2 M11 (line 185). Part of the M-series refactor campaign (M1, M3, M9, M10 shipped; house style per `docs/plans/archive/2026-12-13-m9-orchestrator-job-lifecycle.md` and `docs/plans/2026-12-13-m10-build-synopsis-proposal-refactor.md`).

## Context

Two duplications:

1. **Nested-bracket journal-tag scan, written twice.** `_parse_journal_tag_open` (`kanka_wiki_updater/sync/synopsis_generator.py:262-295`) and `_inject_journal_italics` (`kanka_wiki_updater/sync/synopsis_generator.py:316-395`) each implement a depth-counting scan for the closing `]` of a `[journal:N|Name]` tag — the comment at `synopsis_generator.py:338` literally says "Use the same balanced-bracket logic as `_parse_journal_tag_open`" and then copies it. The copies have already drifted: `_parse_journal_tag_open` requires a numeric ID; the italics copy doesn't. The bare-tag case is handled differently too (`rstrip(']')` vs. no-pipe early-out), and `rstrip(']')` mis-sizes `[journal:5]]` (returns an 11-char `full_match` for a 12-char span).
2. **Truncation heuristic, written twice.** `last in (',', ':', ';', '(', '[')` on the rstripped draft appears in `kanka_wiki_updater/sync/ingest_journal.py:218-222` (new-entity scan) and `kanka_wiki_updater/sync/synopsis_generator.py:1029-1033` (regeneration), each with the same `len(text) > 1` guard quirk.

Intended outcome: one `_split_journal_tag(s) -> (id, name, end_idx) | None` used by both tag consumers; one public `looks_truncated(text)` shared by ingest and regen. Pure refactor — **all existing behavior preserved** (the two drift points above are called out explicitly and resolved toward the stricter `_parse_journal_tag_open` contract, which is a no-op in practice — see Approach).

## Impact analysis (GitNexus, run 2026-12-14)

- `impact({target: "_parse_journal_tag_open", direction: "upstream"})` → **HIGH** risk by graph: 1 direct caller (`_deduplicate_journal_tags`), 3 execution flows (`_process_journal` ingest, `regenerate_proposal`, web `regenerate_entity`), 3 modules.
- `impact({target: "_inject_journal_italics", direction: "upstream"})` → **HIGH** risk by graph: 1 direct caller (`propose_update` at `synopsis_generator.py:736`), same 3 flows, 4 modules.

**Warning per AGENTS.md:** both symbols carry HIGH risk flags. Risk is HIGH-by-graph but LOW-by-design: both are private, single-module helpers sitting on the main synopsis pipeline, with no external importers (verified by grep: `_parse_journal_tag_open` and `_inject_journal_italics` appear nowhere outside `synopsis_generator.py`, and no test imports them directly — coverage is through `propose_update`). Mitigation = contract-preservation rule below + full existing suite green with no test edits + new direct unit tests for the extracted helpers.

## Approach

### Part 1 — `_split_journal_tag` in `sync/synopsis_generator.py`

Replace `_parse_journal_tag_open` with one splitter; both consumers call it.

```python
def _split_journal_tag(s: str) -> tuple[str, str | None, int] | None:
    """Split a leading ``[journal:N|Name]`` (or bare ``[journal:N]``) tag.

    Returns ``(journal_id, name, end_idx)`` where *name* is ``None`` for
    bare tags and *end_idx* is the index just past the closing ``]``
    (so ``s[:end_idx]`` is the full tag, ``s[end_idx:]`` the remainder);
    ``None`` if *s* doesn't start with a well-formed journal tag.
    Names may contain nested brackets (e.g. ``[location:N|...]``), so the
    closing bracket is found by depth counting, not regex.
    """
```

Implementation (replaces both scans verbatim):

```python
    if not s.startswith('[journal:'):
        return None
    rest = s[len('[journal:'):]
    pipe_idx = rest.find('|')
    if pipe_idx < 0:
        # bare [journal:N] — id runs up to the first ']'
        close = rest.find(']')
        if close < 0:
            return None
        journal_id = rest[:close]
        if not journal_id.isdigit():
            return None
        return journal_id, None, len('[journal:') + close + 1
    journal_id = rest[:pipe_idx]
    if not journal_id.isdigit():
        return None
    after_pipe = rest[pipe_idx + 1:]
    depth = 0
    for i, ch in enumerate(after_pipe):
        if ch == '[':
            depth += 1
        elif ch == ']':
            if depth == 0:
                # ']' sits at stripped-index len('[journal:') + pipe_idx + 1 + i
                return journal_id, after_pipe[:i], len('[journal:') + pipe_idx + 2 + i
            depth -= 1
    return None
```

Index math verified against the old code: old `_inject_journal_italics` computed `bracket_end = len('[journal:') + pipe_idx + 1 + close_idx` (position of `]`) and took the remainder as `stripped[bracket_end + 1:]`; `end_idx = bracket_end + 1` = the formula above. Old `_parse_journal_tag_open`'s `full_match` length equals `end_idx` for every tag it accepted.

**Caller rewrite 1 — `_deduplicate_journal_tags`** (`synopsis_generator.py:430-433`): `parsed = _split_journal_tag(stripped)`; on hit, `journal_id, _name, end_idx = parsed` and `rest = stripped[end_idx:]` (replaces `rest = stripped[len(full_tag):]`). Same block-reset logic otherwise.

**Caller rewrite 2 — `_inject_journal_italics`** (`synopsis_generator.py:334-380`): delete the inline scan and the "same balanced-bracket logic" comment; use the splitter:

```python
        parsed = _split_journal_tag(stripped)
        if parsed is None or parsed[1] is None:   # no tag, or bare [journal:N]
            result.append(para)
            continue
        journal_id, name, end_idx = parsed
        name = name.strip()
        ...existing expected_with_i / display_name_map checks unchanged...
        new_para = prefix_spaces + '[journal:' + journal_id + '|<i>' + name + '</i>]' + stripped[end_idx:]
```

**Deliberate drift resolutions (both no-ops in practice):**

- The italics path now requires a numeric journal ID (the parse path always did). Previously a malformed `[journal:abc|Name]` reached the `display_name_map` lookup and fell through because map keys are digit strings; now it's rejected by the splitter. Same outcome (paragraph passes through unchanged), one contract.
- Bare tags: old parse used `rest.rstrip(']')`, which accepts `[journal:5]]` but sizes `full_match` one char short; the new `rest.find(']')` scan is strictly more correct. No real input hits this.

### Part 2 — `looks_truncated(text)` in a new `core/text_utils.py`

New small focused module (house style: `core/colors.py` precedent), because both call sites are in `sync/` and `sync → core` is the established import direction; putting it in `synopsis_generator.py` would add yet another private cross-module import for ingest (the audit's L1 already flags that re-export noise).

```python
"""Small text-processing helpers shared across the pipeline."""

_TRUNCATION_PUNCTUATION = (',', ':', ';', '(', '[')


def looks_truncated(text: str) -> bool:
    """True when *text* ends in punctuation that suggests a cut-off draft.

    Shared truncation heuristic for proposal drafts (new-entity scan and
    regeneration). Note the ``len(text) > 1`` guard: single-character
    drafts are never flagged (preserved verbatim from the two original
    inline copies).
    """
    if not text:
        return False
    last = text.rstrip()[-1:] if len(text) > 1 else ''
    return last in _TRUNCATION_PUNCTUATION
```

**Call sites:**

- `sync/ingest_journal.py:218-222` → `is_truncated = looks_truncated(draft)`; add the import to **both** the relative and absolute import blocks (lines ~54 and ~75 — the file has a dual-import try/except pattern; both must list it or the fallback path breaks).
- `sync/synopsis_generator.py:1029-1033` (in `_regenerate_proposal`'s new-entity branch) → `is_truncated = looks_truncated(draft_entry)`; absolute module-level import `from kanka_wiki_updater.core.text_utils import looks_truncated` — `synopsis_generator.py` imports core absolutely (`from kanka_wiki_updater.core import config` at `:33`), so match that.

**Non-goal — `llm/providers.py:_looks_truncated(result)` stays as-is.** It's a different contract (takes the parsed JSON dict, checks `updated_entry`, and has a *superset* of rules: trailing ` "` / ` '` / `, ` / `\n` when len > 5). The archived plan `docs/plans/archive/2026-12-12-providers-chat-consolidation.md:127` explicitly kept it "unchanged, reused as-is". Merging it into the shared helper would silently make ingest/regen detection more aggressive — out of M11 scope. Add nothing here; optionally a one-line cross-reference comment in `text_utils.py` is enough.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/sync/synopsis_generator.py` | Add `_split_journal_tag`; delete `_parse_journal_tag_open`; rewrite the two call sites; swap inline truncation block for `looks_truncated` import |
| `kanka_wiki_updater/sync/ingest_journal.py` | Import `looks_truncated` (both import blocks); replace inline heuristic at `:218-222` |
| `kanka_wiki_updater/core/text_utils.py` | **New** — `looks_truncated(text)` |
| `tests/test_core/test_text_utils.py` | **New** — unit tests for `looks_truncated` (each punctuation char, clean text, empty, whitespace-only, single-char quirk, trailing-space-after-punctuation via rstrip) |
| `tests/test_sync/test_synopsis_generator_steps.py` | Add a `_split_journal_tag` section (M10 put its helper tests here): named tag with nested `[location:N|...]`, bare tag, tag followed by text (`end_idx` correctness), non-numeric ID → None, no closing bracket → None, empty/short strings → None, `[journal:5]]` edge |

No existing test edits expected — coverage of both areas is through public functions (`propose_update` in `tests/test_sync/test_sync_pipeline.py:428-547, 1257+`; ingest truncation at `:544-547`), which keep identical behavior.

## Reuse

- Nested-bracket scan logic: keep the existing depth-counting loop from `_parse_journal_tag_open` (`synopsis_generator.py:283-295`) as the single implementation body.
- Import pattern: `ingest_journal.py:45-84` uses a dual relative/absolute try-except block (both halves must list the new import); `synopsis_generator.py:33-53` uses absolute `from kanka_wiki_updater.core...` imports.
- Test placement convention: `tests/test_core/` mirrors `core/` (AGENTS.md); helper unit tests go in `test_synopsis_generator_steps.py` per the M10 precedent.

## Steps

- [x] 1. Run `gitnexus_detect_changes` baseline check is N/A (pre-edit); instead re-run `impact` on both targets right before editing (done 2026-12-14 — results above).
- [x] 2. Create `kanka_wiki_updater/core/text_utils.py` with `looks_truncated`.
- [x] 3. Add `_split_journal_tag` to `synopsis_generator.py`; delete `_parse_journal_tag_open`.
- [x] 4. Rewrite `_deduplicate_journal_tags` and `_inject_journal_italics` call sites.
- [x] 5. Replace both inline truncation blocks (`ingest_journal.py:218-222`, `synopsis_generator.py:1029-1033`) with `looks_truncated`; update both import blocks in `ingest_journal.py`.
- [x] 6. Add `tests/test_core/test_text_utils.py` and the `_split_journal_tag` section in `test_synopsis_generator_steps.py`.
- [x] 7. `ruff format .` + `ruff check .`; fix anything flagged.
- [x] 8. Run `pytest` (full suite) — all green, no existing-test edits.
- [x] 9. Run `gitnexus_detect_changes()` before commit; confirm only expected symbols/flows affected.

## Verification

1. `pytest` — full suite green; specifically `tests/test_sync/test_sync_pipeline.py` (truncation flag tests `:428-547`, journal-tag italics/dedup tests `:1257+`) and `tests/test_review/test_review_web.py` (regenerate route tests) untouched and passing.
2. `ruff check .` clean.
3. Spot-check the new helpers directly: `python -c "from kanka_wiki_updater.core.text_utils import looks_truncated; print(looks_truncated('hello,'), looks_truncated('hello.'))"` → `True False`.
4. Optional manual: launch the web review UI (`python -m kanka_wiki_updater.review.web`), confirm the New tab still renders `[journal:N|<i>Name</i>]` tags on existing pending proposals (exercises `_inject_journal_italics` + dedup through the real queue).
5. `gitnexus_detect_changes()` post-edit: expect changed symbols limited to `_deduplicate_journal_tags`, `_inject_journal_italics`, `_parse_journal_tag_open` (removed), `_split_journal_tag` (new), the new-entity scan function in `ingest_journal.py`, and `_regenerate_proposal`; flows affected = the three known synopsis flows, same as the impact analysis predicted.