# Consolidate relation vocabulary into one typed map (audit item 6 / old M7)

## Context

The 2026-12-14 audit (old **M7**, NOT FIXED) flags four hand-maintained,
overlapping relation tables that must be kept in sync by hand:

| Table | Location | Size | Problem |
|---|---|---|---|
| `DEFAULT_ATTITUDES` | `core/default_attitudes.py:9-33` | 17 | snake_case keys (`member_of`, `captor_of`) that don't match real labels; 7 labels absent from the seed set |
| `DEFAULT_RELATION_TYPES` | `sync/relation_types.py:32-121` | 79 | first-run seed set; overlaps the other three |
| `SYMMETRIC_RELATIONS` | `sync/relation_types.py:124-155` | 26 | must be kept ⊆ seed set by hand (verified: currently true) |
| `INVERSE_RELATIONS` | `sync/relation_types.py:157-186` | 27 | keys `captain`/`crew member`/`debtor`/`creditor` not seeded; slash values `'nephew/niece'`, `'uncle/aunt'` written to Kanka verbatim via reciprocals |

Fix direction (audit): "derive all four tables from one typed map".

**User decisions (2026-12-15):**
1. Single source lives in **`core/relation_vocabulary.py`** (no new layering
   inversion; `sync/` and `core/` both derive from it).
2. Slash labels **kept as-is** — pure structural refactor, zero behavior change
   (relation dev on hold; slash labels flagged for the future relation rework).
3. Seed set stays **byte-identical** — vocabulary entries carry a `seeded` flag.

**Constraint:** relation dev ON HOLD — no relation *behavior* changes; live
relation code stays live. All public APIs (`DEFAULT_RELATION_TYPES`,
`SYMMETRIC_RELATIONS`, `INVERSE_RELATIONS`, `DEFAULT_ATTITUDES`,
`attitude_guidance_text`, `is_symmetric_relation`, `get_inverse_label`,
`RELATION_SYSTEM_PROMPT`) keep name, type, and contents.

## Verified facts (data audit, 2026-12-15)

- `SYMMETRIC_RELATIONS ⊆ DEFAULT_RELATION_TYPES` — currently true.
- Inverse-only labels (not seeded): `captain`, `creditor`, `crew member`,
  `debtor` (+ slash values `nephew/niece`, `uncle/aunt` — values only, not keys).
- Attitude-only labels (not seeded): `acquaintance`, `business partner`,
  `captor of`, `debtor`, `devoted follower`, `mortal enemy`, `sworn protector`.
- Union vocabulary = 79 seeded + 4 inverse-only + 6 attitude-only = **89 entries**.
- `DEFAULT_ATTITUDES` snake keys normalize to the same display text via the
  existing `key.replace('_', ' ')` in `attitude_guidance_text()` — derived
  guidance output will be byte-identical.
- `tests/test_sync/test_relation_parsing.py:417-427` does `key.replace('_',' ')`
  on `DEFAULT_ATTITUDES` keys — a no-op on canonical labels, so it keeps passing.

## Approach

New module `core/relation_vocabulary.py`:

```python
@dataclass(frozen=True, slots=True)
class RelationEntry:
    label: str                      # canonical lowercase label ('member of')
    symmetric: bool = False
    inverse: str | None = None      # inverse label; may be a slash label (kept as-is)
    default_attitude: int | None = None
    seeded: bool = False            # included in DEFAULT_RELATION_TYPES

RELATION_VOCABULARY: dict[str, RelationEntry] = { ... }  # 89 entries, keyed by label

# Derived views (module-level, computed once):
DEFAULT_RELATION_TYPES_V = frozenset(...)   # seeded entries
SYMMETRIC_RELATIONS_V    = frozenset(...)   # symmetric entries
INVERSE_RELATIONS_V      = {label: inverse} # entries with inverse set
DEFAULT_ATTITUDES_V      = {label: value}   # entries with attitude set
```

Reciprocal pairs are written **once** per pair (e.g. only `parent` carries
`inverse='child'`; `child` carries `inverse='parent'` is still needed as its
own entry — pairs both need entries since both are seeds; the derivation just
collects `inverse` fields). Existing oddities preserved verbatim, including
`'mother': 'son'` / `'daughter': 'father'` simplifications and one-directional
`'captain': 'crew member'` (no reverse entry needed — derivation is per-entry).

- `sync/relation_types.py`: the three literal tables are replaced by imports of
  the derived views (module-level names kept so `is_symmetric_relation`,
  `get_inverse_label`, `seed_defaults`, and tests work unchanged).
- `core/default_attitudes.py`: `DEFAULT_ATTITUDES` becomes the derived dict
  (canonical label keys); `attitude_guidance_text()` logic unchanged (its
  `replace('_',' ')` becomes a harmless no-op). Module stays as the prompt-facing
  home so `core/prompts.py:3` import is untouched.
- No consumer changes: `relation_types.py` re-exports, `prompts.py` unchanged,
  `synopsis_generator.py` unchanged.

## Files to modify

- **new** `kanka_wiki_updater/core/relation_vocabulary.py` — entry dataclass,
  89-entry map, derived views
- `kanka_wiki_updater/core/default_attitudes.py` — derive `DEFAULT_ATTITUDES`
  from vocabulary; keep `attitude_guidance_text()`
- `kanka_wiki_updater/sync/relation_types.py` — `DEFAULT_RELATION_TYPES`,
  `SYMMETRIC_RELATIONS`, `INVERSE_RELATIONS` become derived re-exports
- **new** `tests/test_core/test_relation_vocabulary.py` — golden-content +
  consistency tests (below)
- `AGENTS.md` — package-layout tree (add `core/relation_vocabulary.py`)

## Reuse

- `attitude_guidance_text()` grouping/formatting logic — kept as-is.
- Existing tests `test_relation_types.py:433-501` and
  `test_relation_parsing.py:417-427` — must pass unmodified (except new file).

## Steps

- [x] 1. GitNexus `impact` (upstream) on `DEFAULT_RELATION_TYPES`,
  `SYMMETRIC_RELATIONS`, `INVERSE_RELATIONS`, `DEFAULT_ATTITUDES` (repo
  `kanka_wiki_updater`) — confirm blast radius matches grep; expect LOW.
- [x] 2. Write `core/relation_vocabulary.py`: `RelationEntry` + 89-entry map
  transcribed from the four current tables (exact contents incl. slash labels
  and `mother→son` simplifications) + derived views.
- [x] 3. Rewrite `core/default_attitudes.py` to derive `DEFAULT_ATTITUDES`
  from the vocabulary; keep `attitude_guidance_text()` unchanged.
- [x] 4. Replace the three literal tables in `sync/relation_types.py` with
  derived imports; leave `is_symmetric_relation` / `get_inverse_label` /
  tracker code untouched.
- [x] 5. Add `tests/test_core/test_relation_vocabulary.py`:
  - golden snapshots: derived tables == exact current contents (79/26/27/17)
  - consistency: `SYMMETRIC_RELATIONS ⊆ DEFAULT_RELATION_TYPES`; every seeded
    entry has a label; inverse keys ⊆ vocabulary keys
  - guidance: `attitude_guidance_text()` byte-equal to current output
- [x] 6. `AGENTS.md` tree entry for the new module.
- [x] 7. `ruff check . --fix && ruff check .`; GitNexus `detect_changes()`.

## Verification

- Full `pytest` suite passes (baseline 894 passed / 17 skipped); existing
  relation tests pass **unmodified**.
- Golden-snapshot test proves derived tables are byte-identical to today's.
- `python3 -c "from kanka_wiki_updater.core.prompts import RELATION_SYSTEM_PROMPT;
  assert 'For **new relations**' in RELATION_SYSTEM_PROMPT"` — prompt bake intact.
- Grep: no literal relation tables remain outside `core/relation_vocabulary.py`.
