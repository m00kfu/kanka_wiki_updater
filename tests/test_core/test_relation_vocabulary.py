"""Golden-content + consistency tests for the consolidated relation vocabulary.

The golden snapshots below are the exact table contents that existed BEFORE the
consolidation (audit item 6 / old M7, 2026-12-15). They must never drift:
relation dev is on hold, so any change to these tables is a behavior change
and needs an explicit plan.
"""

from kanka_wiki_updater.core.relation_vocabulary import (
    DEFAULT_ATTITUDES,
    DEFAULT_RELATION_TYPES,
    INVERSE_RELATIONS,
    RELATION_VOCABULARY,
    SYMMETRIC_RELATIONS,
)

GOLDEN_SEED_TYPES = frozenset(
    {
        'allies',
        'ally',
        'apprentice',
        'assassin',
        'aunt',
        'betrayer',
        'betrothed',
        'blessed by',
        'blood oath',
        'bodyguard',
        'brother',
        'child',
        'client',
        'comrade',
        'comrades',
        'coworker',
        'coworkers',
        'crush',
        'cursed by',
        'daughter',
        'employee',
        'employer',
        'enemies',
        'enemy',
        'ex',
        'familiar',
        'father',
        'fiancee',
        'foe',
        'foes',
        'founder',
        'friend',
        'friends',
        'grandchild',
        'grandparent',
        'guardian',
        'healer',
        'indebted to',
        'informant',
        'kidnapper',
        'leader of',
        'lieutenant',
        'lover',
        'master',
        'member of',
        'mentee',
        'mentor',
        'mother',
        'nemesis',
        'nemesises',
        'nephew',
        'niece',
        'opponent',
        'opponents',
        'owes favor',
        'parent',
        'partner',
        'partners',
        'patron',
        'rescued by',
        'rival',
        'rivals',
        'servant',
        'sibling',
        'siblings',
        'sister',
        'slayer',
        'son',
        'spouse',
        'spouses',
        'spy',
        'student',
        'subordinate',
        'teacher',
        'teammate',
        'teammates',
        'traitor',
        'uncle',
        'ward',
    }
)

GOLDEN_SYMMETRIC = frozenset(
    {
        'allies',
        'ally',
        'comrade',
        'comrades',
        'coworker',
        'coworkers',
        'enemies',
        'enemy',
        'foe',
        'foes',
        'friend',
        'friends',
        'nemesis',
        'nemesises',
        'opponent',
        'opponents',
        'partner',
        'partners',
        'rival',
        'rivals',
        'sibling',
        'siblings',
        'spouse',
        'spouses',
        'teammate',
        'teammates',
    }
)

GOLDEN_INVERSE = {
    'aunt': 'nephew/niece',
    'brother': 'sibling',
    'captain': 'crew member',
    'child': 'parent',
    'creditor': 'debtor',
    'daughter': 'father',
    'debtor': 'creditor',
    'employee': 'employer',
    'employer': 'employee',
    'father': 'son',
    'grandchild': 'grandparent',
    'grandparent': 'grandchild',
    'guardian': 'ward',
    'master': 'servant',
    'mentee': 'mentor',
    'mentor': 'mentee',
    'mother': 'son',
    'nephew': 'uncle/aunt',
    'niece': 'uncle/aunt',
    'parent': 'child',
    'servant': 'master',
    'sister': 'sibling',
    'son': 'father',
    'student': 'teacher',
    'teacher': 'student',
    'uncle': 'nephew/niece',
    'ward': 'guardian',
}

GOLDEN_ATTITUDES = {
    'acquaintance': 15,
    'ally': 50,
    'business partner': 0,
    'captor of': -80,
    'debtor': -30,
    'devoted follower': 85,
    'employer': 0,
    'friend': 50,
    'informant': 15,
    'member of': 0,
    'mortal enemy': -80,
    'nemesis': -80,
    'opponent': -30,
    'rival': -30,
    'sibling': 50,
    'spouse': 85,
    'sworn protector': 85,
}


class TestGoldenSnapshots:
    """Derived tables must equal the pre-consolidation contents exactly."""

    def test_seed_types_match_golden(self):
        assert DEFAULT_RELATION_TYPES == GOLDEN_SEED_TYPES
        assert len(DEFAULT_RELATION_TYPES) == 79

    def test_symmetric_match_golden(self):
        assert SYMMETRIC_RELATIONS == GOLDEN_SYMMETRIC
        assert len(SYMMETRIC_RELATIONS) == 26

    def test_inverse_match_golden(self):
        assert INVERSE_RELATIONS == GOLDEN_INVERSE
        assert len(INVERSE_RELATIONS) == 27

    def test_attitudes_match_golden(self):
        assert DEFAULT_ATTITUDES == GOLDEN_ATTITUDES
        assert len(DEFAULT_ATTITUDES) == 17


class TestVocabularyConsistency:
    """Structural invariants the derived tables must uphold."""

    def test_symmetric_subset_of_seed(self):
        assert SYMMETRIC_RELATIONS <= DEFAULT_RELATION_TYPES

    def test_every_entry_has_a_label_key(self):
        for label, entry in RELATION_VOCABULARY.items():
            assert label == label.strip().lower()
            assert label
            assert entry.seeded or entry.inverse is not None or entry.default_attitude is not None

    def test_inverse_keys_are_vocabulary_labels(self):
        for label in INVERSE_RELATIONS:
            assert label in RELATION_VOCABULARY

    def test_attitude_keys_are_vocabulary_labels(self):
        for label in DEFAULT_ATTITUDES:
            assert label in RELATION_VOCABULARY

    def test_seeded_labels_are_vocabulary(self):
        assert set(RELATION_VOCABULARY) >= DEFAULT_RELATION_TYPES

    def test_vocabulary_size(self):
        # 79 seeded + 4 inverse-only (captain, creditor, crew member, debtor)
        # + 6 attitude-only (acquaintance, business partner, captor of,
        # devoted follower, mortal enemy, sworn protector); debtor is shared.
        assert len(RELATION_VOCABULARY) == 88


class TestGuidanceUnchanged:
    """attitude_guidance_text() output must stay byte-identical to legacy."""

    def test_guidance_text_matches_legacy_output(self):
        from kanka_wiki_updater.core.default_attitudes import attitude_guidance_text

        expected = (
            'For **new relations** (action: create) with no prior attitude, use these suggested '
            'starting points as your baseline before applying any shift:\n'
            '  -80: captor of, mortal enemy, nemesis\n'
            '  -30: debtor, opponent, rival\n'
            '  0: business partner, employer, member of\n'
            '  +15: acquaintance, informant\n'
            '  +50: ally, friend, sibling\n'
            '  +85: devoted follower, spouse, sworn protector\n'
            '\n'
            'Then output `attitude_delta` relative to that baseline.'
        )
        assert attitude_guidance_text() == expected
