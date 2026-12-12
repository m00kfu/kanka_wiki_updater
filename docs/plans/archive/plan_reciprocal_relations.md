# Plan: Reciprocal Relations

## Overview

When adding relations, automatically create reciprocal entries so that relationships are bidirectional in the wiki. For example:
- If Bob is an **Ally** of Alice → also add Alice as an **Ally** of Bob (symmetric).
- If Bob is a **Parent** of Alice → also add Alice as a **Child** of Bob (asymmetric/inverse).

## Design Decisions

1. **Deterministic post-processing, not prompt engineering.** A new `_generate_reciprocals()` function in `synopsis_generator.py` mechanically generates reciprocal entries after the LLM returns its relation_changes. This is more reliable than asking the LLM to follow multi-step instructions and eliminates stale-index bugs with Kanka's `two_way=true`.

2. **LLM emits relations one-directional only.** The system prompt tells the LLM to output each relation once (from the entity being updated TO others). The post-processor handles reciprocity.

3. **No `two_way=True` API optimization.** Two separate API calls per symmetric relation is acceptable at Kanka's 2.1s rate limit. This avoids a correctness bug where the stale entity_index wouldn't see relations created earlier in the same batch.

4. **Inverse mapping with safe fallback.** A hardcoded `INVERSE_RELATIONS` dict covers common asymmetric pairs (parent↔child, employer↔employee). Unknown types fall back to the same label (symmetric assumption), which is a safe default for most relations.

## Revised Data Flow

```
LLM extracts:  Bob → Alice : "Ally"        (action: create)
               Bob → Alice : attitude_delta: +15

synopsis_generator.py post-processing (_generate_reciprocals):
  For each LLM entry, generate reciprocal:
    Alice → Bob : "Ally"                     (same label for symmetric/unknown types)
  
  For asymmetric:
    LLM extracts: Bob → Alice : "Parent"
    Post-process generates: Alice → Bob : "Child"   (inverse map lookup)

sync_engine.py apply_proposal():
  Entry 1 (Bob→Alice, "Parent"): two_way=False
    Kanka creates: Bob→Alice as "Parent"
  Entry 2 (Alice→Bob, "Child"): no reverse match → created normally
    Kanka creates: Alice→Bob as "Child"

For symmetric types:
  Entry 1 (Bob→Alice, "Ally"): two_way=False
    Kanka creates: Bob→Alice as "Ally"
  Entry 2 (Alice→Bob, "Ally"): no reverse match in stale index → created normally
    Kanka creates: Alice→Bob as "Ally"

Existing _has_reverse_same_type guard still works for true duplicates.
```

---

## Step 1: Add Inverse Map and Symmetric Set (`relation_types.py`)

**File**: `kanka_wiki_updater/sync/relation_types.py`

Add at module level (after imports, before class definitions):

```python
# Relations that are naturally bidirectional with the same label.
SYMMETRIC_RELATIONS = frozenset({
    'ally', 'allies', 'enemy', 'enemies', 'rival', 'rivals',
    'nemesis', 'nemesises', 'friend', 'friends', 'foe', 'foes',
    'opponent', 'opponents', 'comrade', 'comrades',
    'sibling', 'siblings', 'spouse', 'spouses',
    'partner', 'partners', 'coworker', 'coworkers',
    'teammate', 'teammates',
})

# Inverse mapping for asymmetric relation pairs.
# Key = label from owner→target; value = inverse label for target→owner.
INVERSE_RELATIONS: dict[str, str] = {
    # Family
    'parent': 'child',
    'child': 'parent',
    'mother': 'son',       # simplified — doesn't distinguish son/daughter
    'father': 'son',
    'son': 'father',
    'daughter': 'father',  # or could be 'parent' for gender-neutral
    'brother': 'sibling',
    'sister': 'sibling',
    'grandparent': 'grandchild',
    'grandchild': 'grandparent',
    'uncle': 'nephew/niece',
    'aunt': 'nephew/niece',
    'nephew': 'uncle/aunt',
    'niece': 'uncle/aunt',
    # Power/authority
    'master': 'servant',
    'servant': 'master',
    'employer': 'employee',
    'employee': 'employer',
    'teacher': 'student',
    'student': 'teacher',
    'mentor': 'mentee',
    'mentee': 'mentor',
    'guardian': 'ward',
    'ward': 'guardian',
    'captain': 'crew member',
    # Other
    'debtor': 'creditor',
    'creditor': 'debtor',
}


def is_symmetric_relation(label: str) -> bool:
    """Return True if *label* is a known symmetric relation type."""
    return label.strip().lower() in SYMMETRIC_RELATIONS


def get_inverse_label(label: str) -> str:
    """Return the inverse label for an asymmetric relation.

    Falls back to the same label (symmetric assumption) when no mapping exists.
    This is a safe default — most relations are symmetric or near-symmetric.
    """
    return INVERSE_RELATIONS.get(label.strip().lower(), label)
```

---

## Step 2: Add Post-Processing for Reciprocals (`synopsis_generator.py`)

**File**: `kanka_wiki_updater/sync/synopsis_generator.py`

Add a new function after `compute_new_attitude()` and before `build_synopsis_proposal()`:

```python
def _generate_reciprocals(relation_changes: list[dict], owner_name: str) -> list[dict]:
    """Generate reciprocal entries for each relation change.

    For every entry in *relation_changes*, adds a mirror entry with owner/target swapped.
    Uses inverse label mapping for asymmetric types (parent<->child) and same label for symmetric/unknown.

    Returns a new list with original entries first, then their reciprocals appended.
    """
    from .relation_types import get_inverse_label  # avoid circular at module load

    result = []
    for rc in relation_changes:
        action = (rc.get('action') or '').strip().lower()
        if action not in ('create', 'update'):
            # Don't generate reciprocals for deletes.
            result.append(dict(rc))
            continue

        target_name = rc.get('target_name', '')
        relation_label = (rc.get('relation') or '').strip()

        if not target_name or not relation_label:
            result.append(dict(rc))
            continue

        # Determine the inverse label for the reciprocal direction.
        inverse_label = get_inverse_label(relation_label)

        reciprocal = {
            'action': action,  # LLM says create -> reciprocal is also create (downstream converts to update if needed)
            'target_name': owner_name,  # the entity being updated becomes the target of the reciprocal
            'relation': inverse_label,
            'attitude_delta': rc.get('attitude_delta'),
            'reason': f'Reciprocal of: {rc.get("reason", "")}',
        }

        # For attitude: reciprocals inherit the computed absolute attitude from the original.
        if 'attitude' in rc:
            reciprocal['attitude'] = rc['attitude']

        result.append(dict(rc))  # original first
        result.append(reciprocal)  # then reciprocal

    return result
```

**Then modify `build_synopsis_proposal()`**: After the attitude delta computation block (~after the `validated_rels` loop, before the return dict), insert:

```python
# -- Generate reciprocals for all relation changes -----------------
# For each owner->target relation, create a target->owner mirror entry.
# Asymmetric types (parent<->child) use inverse labels; symmetric/unknown use same label.
validated_rels = _generate_reciprocals(validated_rels, entity['name'])
```

---

## Step 3: Update the Relation Extraction Prompt (`prompts.py`)

**File**: `kanka_wiki_updater/core/prompts.py`

Replace the existing Rule 2 in `RELATION_SYSTEM_PROMPT` with a simplified version that tells the LLM to emit relations one-directional only:

```
 2. RELATION CHANGES: If the session notes mention new or changed relationships for this entity, include a
     "relation_changes" array in your JSON output. Each entry has:
     {
        "action": "create" | "update" | "delete",
        "target_name": "<entity name>",
        "relation": "<free-text relation label>",
        "attitude_delta": <integer change to apply, e.g. 15 or -20>,
        "reason": "<brief explanation>"
     }
     KNOWN RELATION TYPES FOR THIS CAMPAIGN: {known_types_list}
     - Prefer an existing type if one fits. If none fits, propose a new one.
     - When proposing something new, briefly justify it.

 3. RECIPROCAL RELATIONS: You only need to extract relations in ONE direction (from the entity being updated TO others). The system will automatically generate reciprocal entries for you. Do NOT include both directions yourself — just output each relation once with action "create" or "update".
```

---

## Step 4: No Changes to `sync_engine.py` or `kanka_client.py`

Per the advisor's review, **do not add `two_way=True`**. The existing code passes `two_way=False` by default. Two separate API calls per symmetric relation is acceptable at Kanka's rate limit and avoids a stale-index correctness bug.

The existing `_has_reverse_same_type` guard in `sync_engine.py` (~line 305) still works correctly for true duplicates. Legitimate reciprocal pairs (different owner_id/target_id, possibly different labels) are not affected by this guard.

---

## Step 5: Add Tests

### New file: `tests/test_sync/test_relation_reciprocals.py`

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kanka_wiki_updater.sync.synopsis_generator import _generate_reciprocals


def test_symmetric_relation_generates_same_label():
    """Ally -> Ally reciprocal (same label both ways)."""
    rcs = [{'action': 'create', 'target_name': 'Bob', 'relation': 'Ally'}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 2
    # Original preserved
    assert result[0]['action'] == 'create'
    assert result[0]['target_name'] == 'Bob'
    assert result[0]['relation'] == 'Ally'
    # Reciprocal has same label
    assert result[1]['action'] == 'create'
    assert result[1]['target_name'] == 'Alice'
    assert result[1]['relation'] == 'Ally'


def test_asymmetric_relation_generates_inverse_label():
    """Parent -> Child reciprocal (different labels)."""
    rcs = [{'action': 'create', 'target_name': 'Bob', 'relation': 'Parent'}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 2
    assert result[0]['relation'] == 'Parent'
    assert result[1]['relation'] == 'Child'
    assert result[1]['target_name'] == 'Alice'


def test_delete_not_doubled():
    """Delete actions are passed through without generating a reciprocal."""
    rcs = [{'action': 'delete', 'target_name': 'Bob', 'relation': 'Enemy'}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 1
    assert result[0]['action'] == 'delete'


def test_unknown_relation_defaults_to_symmetric():
    """Uncommon relation type falls back to same label (safe default)."""
    rcs = [{'action': 'create', 'target_name': 'Bob', 'relation': 'Blood Oath'}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 2
    # Unknown types assume symmetric (same label both ways) — safe default.
    assert result[1]['relation'] == 'Blood Oath'


def test_attitude_inherited_by_reciprocal():
    """Reciprocal inherits the computed absolute attitude from original."""
    rcs = [{'action': 'create', 'target_name': 'Bob', 'relation': 'Ally',
            'attitude': 45, 'attitude_delta': 10}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert result[1]['attitude'] == 45


def test_multiple_relations_each_get_reciprocal():
    """Multiple relation changes each produce their own reciprocal."""
    rcs = [
        {'action': 'create', 'target_name': 'Bob', 'relation': 'Ally'},
        {'action': 'update', 'target_name': 'Carol', 'relation': 'Enemy', 'attitude': -60},
    ]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 4
    # Originals first, then reciprocals
    assert result[0]['target_name'] == 'Bob'
    assert result[1]['target_name'] == 'Carol'
    assert result[2]['target_name'] == 'Alice'  # reciprocal of Bob
    assert result[3]['target_name'] == 'Alice'  # reciprocal of Carol


def test_empty_input():
    rcs = []
    result = _generate_reciprocals(rcs, owner_name='Alice')
    assert result == []


def test_case_insensitive_inverse_lookup():
    """'parent', 'Parent', 'PARENT' all map to 'child'."""
    for label in ('parent', 'Parent', 'PARENT'):
        rcs = [{'action': 'create', 'target_name': 'Bob', 'relation': label}]
        result = _generate_reciprocals(rcs, owner_name='Alice')
        assert result[1]['relation'].lower() == 'child'


def test_update_action_preserved():
    """Update actions are preserved on reciprocals (not converted to create)."""
    rcs = [{'action': 'update', 'target_name': 'Bob', 'relation': 'Rival'}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 2
    assert result[1]['action'] == 'update'


def test_empty_relation_label_no_reciprocal():
    """Entries with empty relation labels are passed through without reciprocal."""
    rcs = [{'action': 'create', 'target_name': 'Bob', 'relation': ''}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 1


def test_empty_target_no_reciprocal():
    """Entries with empty target names are passed through without reciprocal."""
    rcs = [{'action': 'create', 'target_name': '', 'relation': 'Ally'}]
    result = _generate_reciprocals(rcs, owner_name='Alice')

    assert len(result) == 1
```

### Additions to `tests/test_sync/test_relation_types.py`

```python
from kanka_wiki_updater.sync.relation_types import is_symmetric_relation, get_inverse_label


def test_is_symmetric_relation():
    assert is_symmetric_relation('Ally') is True
    assert is_symmetric_relation('enemy') is True
    assert is_symmetric_relation('Rival') is True
    assert is_symmetric_relation('spouse') is True
    # Asymmetric types return False
    assert is_symmetric_relation('parent') is False
    assert is_symmetric_relation('child') is False
    assert is_symmetric_relation('mother') is False
    # Unknown/empty returns False
    assert is_symmetric_relation('Blood Oath') is False
    assert is_symmetric_relation('') is False


def test_get_inverse_label():
    assert get_inverse_label('parent') == 'child'
    assert get_inverse_label('child') == 'parent'
    assert get_inverse_label('mother') == 'son'
    assert get_inverse_label('father') == 'son'
    # Symmetric types not in inverse map — fall through to same label default
    assert get_inverse_label('ally') == 'ally'  # not in INVERSE_RELATIONS, defaults to self
    # Unknown type falls back to same label (safe symmetric assumption)
    assert get_inverse_label('Blood Oath') == 'Blood Oath'


def test_get_inverse_label_case_insensitive():
    assert get_inverse_label('PARENT') == 'child'
    assert get_inverse_label('Child') == 'parent'
```

---

## Files Changed Summary

| File | Change |
|------|--------|
| `kanka_wiki_updater/sync/relation_types.py` | Add `SYMMETRIC_RELATIONS`, `INVERSE_RELATIONS`, `is_symmetric_relation()`, `get_inverse_label()` |
| `kanka_wiki_updater/sync/synopsis_generator.py` | Add `_generate_reciprocals()` function; call it after attitude computation in `build_synopsis_proposal()` |
| `kanka_wiki_updater/core/prompts.py` | Simplify `RELATION_SYSTEM_PROMPT`: tell LLM to emit relations one-directional only (system handles reciprocals) |
| `tests/test_sync/test_relation_reciprocals.py` | **New** — tests for `_generate_reciprocals()` |
| `tests/test_sync/test_relation_types.py` | Add tests for `is_symmetric_relation()` and `get_inverse_label()` |

## What Does NOT Change

- **`sync_engine.py`**: No modifications. The existing code works correctly with mechanically-generated reciprocals. Two API calls per symmetric relation is acceptable.
- **`kanka_client.py`**: No changes. `two_way` parameter stays unused (defaults to False).
- **Review UI (`review/web/__init__.py`, `queue_manager.py`)**: No changes. Reciprocals appear naturally in the existing `relation_changes` display.

## Risks & Mitigations

1. **LLM may emit relations that don't exist as targets** (hallucinated entity names): The existing `sync_engine.py` already handles this — `_resolve()` returns None, and a warning is emitted: `"Skipped create relation -> X: entity not found in Kanka."`. No new handling needed.

2. **Reciprocal for an update action**: If the LLM says "update Bob to Friend", the reciprocal will also be "update Alice to Friend". The existing `resolve_creates_to_updates` only converts creates->updates; updates pass through unchanged. This is correct — if Alice already has a relation to the original entity, it'll be updated; if not, Kanka may return an error (which the existing error handling catches).

3. **Attitude delta on reciprocals**: The reciprocal inherits the computed absolute `attitude` from the original entry. For symmetric relations this is reasonable (if Bob thinks +45 of Alice, Alice probably thinks similarly of Bob). For asymmetric relations it may be wrong (a parent doesn't necessarily have the same attitude as their child). This is a minor issue — the reviewer can adjust attitudes in the UI.

4. **Performance**: Doubling relation entries means ~2x API calls for relations. At 2.1s per call, this adds ~0-3 seconds per proposal (depending on how many relations are extracted). Negligible.
