# Consolidate entity-kind alternation in wiki-link regexes

## Context

Review finding **M4**: the nine-entity-kind alternation
`entity|character|location|organisation|monster|deity|background|class|subrace|race`
is hardcoded in **five regexes across three files** (the original report cited
`sync_engine.py:99-101`, but since commit `523fdea` that regex lives in
`core/entity_match.py`). If Kanka adds an entity type, every copy must be found
and edited in sync; missing one produces silent resolution failures.

### Current inventory (verified against HEAD `523fdea`)

| Site | Regex | Pattern shape | Capture groups |
|---|---|---|---|
| `kanka_wiki_updater/core/mentions.py:14-16` | `MENTION_RE` | `\[(?:KINDS):(\d+)` | g1 = id |
| `kanka_wiki_updater/core/mentions.py:17-19` | `MENTION_DISPLAY_RE` | `(\[(?:KINDS):\d+)\|[^\]]*\]` | g1 = `[kind:id` (used with `.sub(r'\1]')`) |
| `kanka_wiki_updater/core/mentions.py:20-22` | `LINK_SPAN_RE` | `\[(?:KINDS):\d+(?:\|[^\]]*)?\]` | none |
| `kanka_wiki_updater/core/entity_match.py:145-147` | `_WIKI_LINK_RE` | byte-identical to `MENTION_RE` | g1 = id |
| `kanka_wiki_updater/sync/synopsis_generator.py:172-174` | `_ENTITY_LINK_ID_ONLY_RE` | `\[({KINDS}):(\d+)\]` — matches ID-only links, **captures the kind** | g1 = kind, g2 = id |

All five are consumed in-place:

- `MENTION_DISPLAY_RE` — `core/mentions.py:76`, `sync/ingest_journal.py:49,69,183`
- `MENTION_RE` — `core/mentions.py:82` (`linked_entity_ids`)
- `LINK_SPAN_RE` — `core/mentions.py:343,382`
- `_WIKI_LINK_RE` — `core/entity_match.py:180` (`resolve_entity_name`, tier 1)
- `_ENTITY_LINK_ID_ONLY_RE` — `sync/synopsis_generator.py:200` (`_resolve_entity_links`, reconstructs `[kind:eid|name]` from g1/g2)

### Import graph (no circular-import risk)

- `core/mentions.py` — stdlib-only (`html`, `re`, `difflib`). Lowest level.
- `core/entity_match.py` — stdlib-only; **no project imports at all**. Safe to add `from kanka_wiki_updater.core.mentions import …`.
- `sync/synopsis_generator.py` — **already imports from `core.mentions`** (line 40, `JOURNAL_LINK_RE` etc.); just extend that import.

## Approach

Define the kind list **once** in `core/mentions.py` as a public tuple plus a
pre-joined alternation fragment, and compose every regex from it:

```python
# core/mentions.py
# Single source of truth for the entity kinds Kanka uses in wiki-link
# syntax ([character:123|Name], [entity:456], …). All wiki-link regexes
# in the codebase are composed from this — adding a kind here updates them all.
ENTITY_KINDS = (
    'entity', 'character', 'location', 'organisation',
    'monster', 'deity', 'background', 'class', 'subrace', 'race',
)
KINDS_ALT = '|'.join(ENTITY_KINDS)  # raw alternation fragment for regex composition

MENTION_RE = re.compile(rf'\[(?:{KINDS_ALT}):(\d+)')
MENTION_DISPLAY_RE = re.compile(rf'(\[(?:{KINDS_ALT}):\d+)\|[^\]]*\]')
LINK_SPAN_RE = re.compile(rf'\[(?:{KINDS_ALT}):\d+(?:\|[^\]]*)?\]')
```

Key points:

- **Group numbering is preserved** at every site because the shared fragment is
  interpolated inside `(?:…)` exactly where the inline alternation sits today.
  `MENTION_DISPLAY_RE`'s outer `(\[…\d+)` group and `_ENTITY_LINK_ID_ONLY_RE`'s
  kind/id groups keep their existing indices — no call-site changes needed.
- `_ENTITY_LINK_ID_ONLY_RE` needs the **capturing** variant, so it interpolates
  `KINDS_ALT` inside a capturing group: `rf'\[({KINDS_ALT}):(\d+)\]'`.
- Names are public (`ENTITY_KINDS`, `KINDS_ALT`) because they are imported
  cross-module; no underscore-private imports across files.
- Kind names contain no regex metacharacters (all `[a-z]+`), so plain string
  interpolation is safe; the guard test asserts this.

**Rejected alternatives:**

- *Builder helpers* (`def wiki_link_re(capture_kind=…, id_only=…)`) — three
  structurally different regex shapes don't unify cleanly behind one builder;
  a shared fragment string is simpler and equally DRY.
- *Aliasing `MENTION_RE` as `_WIKI_LINK_RE` in `entity_match.py`* (they are
  byte-identical) — works, but hides that the two are the same construct and
  couples the resolution module to mention-module naming; recomposing from
  `KINDS_ALT` keeps local names and semantics.

## Files to modify

| File | Change |
|---|---|
| `kanka_wiki_updater/core/mentions.py` | Add `ENTITY_KINDS` + `KINDS_ALT`; recompose `MENTION_RE`, `MENTION_DISPLAY_RE`, `LINK_SPAN_RE` from the fragment |
| `kanka_wiki_updater/core/entity_match.py` | Import `KINDS_ALT` from `core.mentions`; recompose `_WIKI_LINK_RE` |
| `kanka_wiki_updater/sync/synopsis_generator.py` | Extend existing `core.mentions` import (line ~40) with `KINDS_ALT`; recompose `_ENTITY_LINK_ID_ONLY_RE` with capturing kind group |
| `tests/test_core/test_mentions.py` | Add divergence-guard test (see Steps) |
| `AGENTS.md` | One-line note in the `core/mentions.py` table row: single source of truth for entity-link kinds |

## Reuse

- `core/mentions.py` already owns the mention/link regex family (`JOURNAL_LINK_RE`,
  `strip_journal_links`, `linked_entity_ids`) — the natural home for the shared constant.
- `sync/synopsis_generator.py:40` already has a `from kanka_wiki_updater.core.mentions import (…)` block — extend it, no new import statement.
- Existing behavior tests already cover all five regexes indirectly and must stay green unchanged:
  `tests/test_core/test_mentions.py`, `tests/test_core/test_entity_match.py:269-287` (wiki-link tier of `resolve_entity_name`), `tests/test_sync/test_sync_pipeline.py:1349-1374` (`_resolve_entity_links`).

## Steps

- [x] 1. In `core/mentions.py`: add `ENTITY_KINDS` tuple + `KINDS_ALT` fragment above the regex block; recompose the three regexes with f-strings interpolating `KINDS_ALT` (patterns byte-equivalent to today).
- [x] 2. In `core/entity_match.py`: add `from kanka_wiki_updater.core.mentions import KINDS_ALT` (follow the file's existing import style); recompose `_WIKI_LINK_RE`.
- [x] 3. In `sync/synopsis_generator.py`: add `KINDS_ALT` to the existing mentions import; recompose `_ENTITY_LINK_ID_ONLY_RE` as `rf'\[({KINDS_ALT}):(\d+)\]'`.
- [x] 4. Add guard test in `tests/test_core/test_mentions.py`:
  - assert every kind in `ENTITY_KINDS` matches `[a-z]+` (no regex metacharacters);
  - for each kind, assert all five regexes match `[kind:123]`, the display forms match `[kind:123|Name]`, and `_ENTITY_LINK_ID_ONLY_RE` does **not** match the display form (ID-only contract).
  - imports: `MENTION_RE`/`MENTION_DISPLAY_RE`/`LINK_SPAN_RE`/`ENTITY_KINDS` from `core.mentions`, `_WIKI_LINK_RE` from `core.entity_match`, `_ENTITY_LINK_ID_ONLY_RE` from `sync.synopsis_generator`.
- [x] 5. Update the `core/mentions.py` row in `AGENTS.md` to mention it is the single source of truth for entity-link kinds.
- [x] 6. `ruff format . && ruff check .` then `pytest`.

## Verification

1. **No stragglers:** `grep -rn "entity|character|location" kanka_wiki_updater/` must return only the `ENTITY_KINDS` definition site in `core/mentions.py` (no hardcoded alternation left anywhere).
2. **Tests:** `pytest` — full suite green, especially:
   - `tests/test_core/test_mentions.py` (incl. new guard test),
   - `tests/test_core/test_entity_match.py::…wiki link…` (`resolve_entity_name('[organisation:9419438|Zhentarim]')` → id),
   - `tests/test_sync/test_sync_pipeline.py::test_resolve_entity_links_expands_id_only_links` (kind/id capture intact).
3. **Lint:** `ruff check .` clean, `ruff format --check .` clean.
4. **Byte-equivalence sanity (optional but cheap):** a one-off Python snippet compiling old vs new patterns and asserting identical `.pattern` strings, run before committing.

## Out of scope

- Prose mentions of link syntax in `core/prompts.py` (LLM instructions) — not regexes; a new kind would need a prompt touch-up too, but that's a content change, not this refactor.
- `review/web/static/js/app.js:29` plural endpoint names (`characters`, `locations`, …) — API endpoint lists, unrelated to wiki-link kinds.
- Deriving the kind list dynamically from the Kanka API — the API has no stable "link kinds" endpoint contract for this; a hardcoded tuple is the pragmatic single source of truth.