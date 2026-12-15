"""Single source of truth for the campaign relation vocabulary.

Every relation-label table in the codebase derives from :data:`RELATION_VOCABULARY`
here — no hand-maintained parallel lists:

- ``DEFAULT_RELATION_TYPES`` (first-run seed set)      → ``sync/relation_types.py``
- ``SYMMETRIC_RELATIONS`` (reciprocal same-label set) → ``sync/relation_types.py``
- ``INVERSE_RELATIONS`` (asymmetric inverse map)      → ``sync/relation_types.py``
- ``DEFAULT_ATTITUDES`` (starting-attitude guidelines) → ``core/default_attitudes.py``

Entries are keyed by canonical lowercase label. Notes preserved from the legacy
tables (relation dev is on hold — do NOT "fix" semantics here without a plan):

- ``inverse`` values may be slash labels (``'nephew/niece'``); reciprocal
  generation writes them to Kanka verbatim. Kept as-is deliberately.
- ``mother → son`` / ``daughter → father`` are known simplifications that don't
  distinguish gendered inverses.
- ``seeded`` marks labels included in the first-run ``DEFAULT_RELATION_TYPES``
  seed; attitude-only and inverse-only labels are intentionally not seeded.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RelationEntry:
    """One relation label and its derived-table metadata."""

    symmetric: bool = False
    """True if the relation is bidirectional with the same label."""

    inverse: str | None = None
    """Inverse label for the opposite direction; ``None`` for symmetric/unknown.
    May be a slash label (e.g. ``'nephew/niece'``) — kept verbatim on purpose."""

    default_attitude: int | None = None
    """Suggested starting attitude for brand-new relations (Kanka scale -100…+100)."""

    seeded: bool = False
    """True if the label is part of the first-run DEFAULT_RELATION_TYPES seed set."""


RELATION_VOCABULARY: dict[str, RelationEntry] = {
    'acquaintance': RelationEntry(default_attitude=15),
    'allies': RelationEntry(symmetric=True, seeded=True),
    'ally': RelationEntry(symmetric=True, default_attitude=50, seeded=True),
    'apprentice': RelationEntry(seeded=True),
    'assassin': RelationEntry(seeded=True),
    'aunt': RelationEntry(inverse='nephew/niece', seeded=True),
    'betrayer': RelationEntry(seeded=True),
    'betrothed': RelationEntry(seeded=True),
    'blessed by': RelationEntry(seeded=True),
    'blood oath': RelationEntry(seeded=True),
    'bodyguard': RelationEntry(seeded=True),
    'brother': RelationEntry(inverse='sibling', seeded=True),
    'business partner': RelationEntry(default_attitude=0),
    'captain': RelationEntry(inverse='crew member'),
    'captor of': RelationEntry(default_attitude=-80),
    'child': RelationEntry(inverse='parent', seeded=True),
    'client': RelationEntry(seeded=True),
    'comrade': RelationEntry(symmetric=True, seeded=True),
    'comrades': RelationEntry(symmetric=True, seeded=True),
    'coworker': RelationEntry(symmetric=True, seeded=True),
    'coworkers': RelationEntry(symmetric=True, seeded=True),
    'creditor': RelationEntry(inverse='debtor'),
    'crush': RelationEntry(seeded=True),
    'cursed by': RelationEntry(seeded=True),
    'daughter': RelationEntry(inverse='father', seeded=True),
    'debtor': RelationEntry(inverse='creditor', default_attitude=-30),
    'devoted follower': RelationEntry(default_attitude=85),
    'employee': RelationEntry(inverse='employer', seeded=True),
    'employer': RelationEntry(inverse='employee', default_attitude=0, seeded=True),
    'enemies': RelationEntry(symmetric=True, seeded=True),
    'enemy': RelationEntry(symmetric=True, seeded=True),
    'ex': RelationEntry(seeded=True),
    'familiar': RelationEntry(seeded=True),
    'father': RelationEntry(inverse='son', seeded=True),
    'fiancee': RelationEntry(seeded=True),
    'foe': RelationEntry(symmetric=True, seeded=True),
    'foes': RelationEntry(symmetric=True, seeded=True),
    'founder': RelationEntry(seeded=True),
    'friend': RelationEntry(symmetric=True, default_attitude=50, seeded=True),
    'friends': RelationEntry(symmetric=True, seeded=True),
    'grandchild': RelationEntry(inverse='grandparent', seeded=True),
    'grandparent': RelationEntry(inverse='grandchild', seeded=True),
    'guardian': RelationEntry(inverse='ward', seeded=True),
    'healer': RelationEntry(seeded=True),
    'indebted to': RelationEntry(seeded=True),
    'informant': RelationEntry(default_attitude=15, seeded=True),
    'kidnapper': RelationEntry(seeded=True),
    'leader of': RelationEntry(seeded=True),
    'lieutenant': RelationEntry(seeded=True),
    'lover': RelationEntry(seeded=True),
    'master': RelationEntry(inverse='servant', seeded=True),
    'member of': RelationEntry(default_attitude=0, seeded=True),
    'mentee': RelationEntry(inverse='mentor', seeded=True),
    'mentor': RelationEntry(inverse='mentee', seeded=True),
    'mortal enemy': RelationEntry(default_attitude=-80),
    'mother': RelationEntry(inverse='son', seeded=True),
    'nemesis': RelationEntry(symmetric=True, default_attitude=-80, seeded=True),
    'nemesises': RelationEntry(symmetric=True, seeded=True),
    'nephew': RelationEntry(inverse='uncle/aunt', seeded=True),
    'niece': RelationEntry(inverse='uncle/aunt', seeded=True),
    'opponent': RelationEntry(symmetric=True, default_attitude=-30, seeded=True),
    'opponents': RelationEntry(symmetric=True, seeded=True),
    'owes favor': RelationEntry(seeded=True),
    'parent': RelationEntry(inverse='child', seeded=True),
    'partner': RelationEntry(symmetric=True, seeded=True),
    'partners': RelationEntry(symmetric=True, seeded=True),
    'patron': RelationEntry(seeded=True),
    'rescued by': RelationEntry(seeded=True),
    'rival': RelationEntry(symmetric=True, default_attitude=-30, seeded=True),
    'rivals': RelationEntry(symmetric=True, seeded=True),
    'servant': RelationEntry(inverse='master', seeded=True),
    'sibling': RelationEntry(symmetric=True, default_attitude=50, seeded=True),
    'siblings': RelationEntry(symmetric=True, seeded=True),
    'sister': RelationEntry(inverse='sibling', seeded=True),
    'slayer': RelationEntry(seeded=True),
    'son': RelationEntry(inverse='father', seeded=True),
    'spouse': RelationEntry(symmetric=True, default_attitude=85, seeded=True),
    'spouses': RelationEntry(symmetric=True, seeded=True),
    'spy': RelationEntry(seeded=True),
    'student': RelationEntry(inverse='teacher', seeded=True),
    'subordinate': RelationEntry(seeded=True),
    'sworn protector': RelationEntry(default_attitude=85),
    'teacher': RelationEntry(inverse='student', seeded=True),
    'teammate': RelationEntry(symmetric=True, seeded=True),
    'teammates': RelationEntry(symmetric=True, seeded=True),
    'traitor': RelationEntry(seeded=True),
    'uncle': RelationEntry(inverse='nephew/niece', seeded=True),
    'ward': RelationEntry(inverse='guardian', seeded=True),
}


# ---------------------------------------------------------------------------
# Derived views — computed once from RELATION_VOCABULARY
# ---------------------------------------------------------------------------

DEFAULT_RELATION_TYPES: frozenset[str] = frozenset(
    label for label, entry in RELATION_VOCABULARY.items() if entry.seeded
)

SYMMETRIC_RELATIONS: frozenset[str] = frozenset(
    label for label, entry in RELATION_VOCABULARY.items() if entry.symmetric
)

INVERSE_RELATIONS: dict[str, str] = {
    label: entry.inverse for label, entry in RELATION_VOCABULARY.items() if entry.inverse is not None
}

DEFAULT_ATTITUDES: dict[str, int] = {
    label: entry.default_attitude for label, entry in RELATION_VOCABULARY.items() if entry.default_attitude is not None
}
