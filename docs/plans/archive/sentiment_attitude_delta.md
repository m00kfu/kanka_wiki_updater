# Implementation Plan: LLM-Derived Attitude Delta for Relations (Revised)

## Overview

Extend the existing single LLM call in `build_synopsis_proposal()` to produce an **`attitude_delta`** per relation change. The delta is computed by the LLM (which understands RPG narrative context) and applied as:

```
new_score = clamp(current_kanka_score + delta, -100, 100)
```

No extra API calls — just a new field in the existing JSON response.

---

## 1. Update Prompt Schema

**File:** `kanka_wiki_updater/core/prompts.py`

In `SYSTEM_PROMPT`, Rule 11 (relation_changes schema), **replace** the current schema with:

```python
"relation_changes": [
    {
        "action": "<create|update|delete>",
        "target_name": "<entity name>",
        "relation": "<relation type label>",
        "attitude_delta": <integer change to apply, e.g. 15 or -20>,
        "reason": "<brief explanation>"
    }
],
```

**Remove `attitude` from the schema entirely.** The LLM should reason only about the *change*, not an absolute value. This avoids confusing the model about which field to fill.

Add a new instruction in the system prompt (around Rule 10-11 area):

> **Attitude Delta:** For each relation change, estimate how this session should shift your opinion of them on Kanka's scale (-100 to +100). Provide only the *change* (delta), not an absolute value. Use these guidelines:
> - **+25**: Major positive — saving a life, completing a quest together, major favor
> - **+15**: Positive shift — friendly conversation, paying a bribe, successful cooperation
> - **+5**: Slight positive nudge — polite exchange, minor helpful act
> - **0**: Neutral — no clear directional change to the relationship (use this if unsure)
> - **-5**: Slight negative — failed persuasion, minor slight, awkward interaction
> - **-10**: Minor negative — insult, getting caught stealing something small, broken promise
> - **-15**: Moderate negative — betrayal of trust, major disagreement, public humiliation
> - **-30**: Major negative — attacking them, betraying a faction, stealing something valuable
>
> If the session doesn't clearly affect this relationship, use `attitude_delta: 0`. The delta is applied to their current Kanka score (e.g., if they're at 30 and the delta is -15, the new score becomes 15).

---

## 2. Add Helper Functions in Synopsis Generator

**File:** `kanka_wiki_updater/sync/synopsis_generator.py`

### 2a. Define `_rel_target()` locally (duplicated from sync_engine.py)

Add near the top of the file, after existing imports:

```python
def _rel_target(rel):
    """Extract the target_id from a Relation model or dict.

    NOTE: Duplicated from sync_engine.py — keep in sync if that module changes.
          Extract to a shared utility if more callers are needed.
    """
    return getattr(rel, 'target_id', None) or (rel.get('target_id') if isinstance(rel, dict) else None)
```

### 2b. Add helper functions

Add after `_rel_target()`:

```python
def _resolve_target_name(target_name: str, index: dict) -> int | None:
    """Find an entity's ID by name using the entity index.

    Used to look up the current attitude score for a relation target.
    Case-insensitive exact match on entity name.
    """
    needle = target_name.strip().lower()
    if not needle:
        return None
    for eid, data in index.items():
        if (data.get('name') or '').strip().lower() == needle:
            return eid
    return None


def _get_current_attitude(entity_relations: list, target_id: int) -> int | None:
    """Find the current attitude score for a relation targeting *target_id*.

    Returns ``None`` if no matching relation exists (new relationship).
    """
    for rel in entity_relations:
        if _rel_target(rel) == target_id:
            return rel.get('attitude')
    return None


def compute_new_attitude(current_score: int | None, delta: int) -> int:
    """Add a sentiment delta to an existing Kanka attitude score and clamp.

    Parameters
    ----------
    current_score : int or None
        The entity's current attitude toward the target (Kanka scale −100…+100),
        or ``None`` if no prior relation exists.
    delta : int
        The LLM-derived change to apply.

    Returns
    -------
    int
        The new clamped score in [−100, 100]. If *current_score* is None,
        returns the delta as-is (clamped).
    """
    if current_score is None:
        current_score = 0  # neutral baseline for new relations

    return max(-100, min(100, current_score + delta))
```

---

## 3. Apply Delta Override in `build_synopsis_proposal()`

**File:** `kanka_wiki_updater/sync/synopsis_generator.py`

In `build_synopsis_proposal()`, **after** the LLM result is parsed and relation changes are validated (right after the `validated_rels` loop, before the return dict), add:

```python
    # ── Apply attitude deltas from LLM output ────────────────────
    if validated_rels:
        for rc in validated_rels:
            action = (rc.get("action") or "").strip().lower()
            if action not in ("create", "update"):
                continue

            delta = rc.pop("attitude_delta", None)  # transient field, remove from output
            if delta is None:
                continue  # LLM didn't provide a delta — leave attitude as-is (backward compat)

            target_name = rc.get("target_name", "")
            entity_relations = (entity.get('relations') or [])
            target_id = _resolve_target_name(target_name, index)
            current_score = _get_current_attitude(entity_relations, target_id) if target_id else None

            # If target_name doesn't resolve but delta was provided:
            # - For "create": apply delta from baseline 0 (new relation)
            # - For "update": still apply it — the LLM may have misspelled the name;
            #   the reviewer can correct it in the UI.
            rc["attitude"] = compute_new_attitude(current_score, delta)

    return {
        ...  # existing return dict — attitude is now numeric and clamped
    }
```

**Key design decisions:**
- `rc.pop("attitude_delta", None)` removes the field from the proposal so it doesn't get stored in `pending_changes.json` (it's a transient computation, not persisted data). The `attitude` field holds the final computed value.
- If the LLM returns `"attitude_delta": 0`, we **still apply it** — zero is an intentional signal that the relationship didn't change, and the reviewer can see this was considered.
- If the LLM omits `attitude_delta` entirely (backward compat with old prompt versions), we leave attitude as-is.
- Unresolved target names still get the delta applied from baseline 0 — better to show a computed value than nothing; the reviewer can fix misspellings in the UI.

---

## 4. Write Tests

### 4a. New test file: `tests/test_sync/test_attitude_helpers.py`

Tests for all helper functions (unit tests, no LLM calls):

```python
"""Unit tests for attitude delta helpers in synopsis_generator."""

from kanka_wiki_updater.sync.synopsis_generator import (
    _get_current_attitude,
    _rel_target,
    _resolve_target_name,
    compute_new_attitude,
)


# ── _rel_target tests ─────────────────────────────────────────────


def test_rel_target_from_dict():
    assert _rel_target({'target_id': 456}) == 456
    assert _rel_target({}) is None


def test_rel_target_from_object():
    class Rel:
        target_id = 789
    assert _rel_target(Rel()) == 789


# ── _resolve_target_name tests ────────────────────────────────────


def test_exact_match_case_insensitive():
    index = {1: {'name': 'Alice'}, 2: {'name': 'Bob'}}
    assert _resolve_target_name('Alice', index) == 1
    assert _resolve_target_name('bob', index) == 2


def test_no_match():
    index = {1: {'name': 'Alice'}, 2: {'name': 'Bob'}}
    assert _resolve_target_name('Charlie', index) is None


def test_empty_and_whitespace_names():
    index = {1: {'name': 'Alice'}}
    assert _resolve_target_name('', index) is None
    assert _resolve_target_name('   ', index) is None


def test_whitespace_in_entity_name():
    index = {1: {'name': '  Alice  '}}
    assert _resolve_target_name('Alice', index) == 1


# ── _get_current_attitude tests ───────────────────────────────────


def test_found_existing_relation():
    relations = [
        {'target_id': 456, 'relation': 'Ally', 'attitude': 30},
        {'target_id': 789, 'relation': 'Enemy', 'attitude': -50},
    ]
    assert _get_current_attitude(relations, 456) == 30
    assert _get_current_attitude(relations, 789) == 50


def test_missing_relation():
    relations = [{'target_id': 456, 'relation': 'Ally', 'attitude': 30}]
    assert _get_current_attitude(relations, 999) is None


def test_empty_relations_list():
    assert _get_current_attitude([], 123) is None


def test_none_attitude_value():
    relations = [{'target_id': 456, 'relation': 'Acquaintance', 'attitude': None}]
    assert _get_current_attitude(relations, 456) is None


# ── compute_new_attitude tests ────────────────────────────────────


def test_positive_delta_on_existing_score():
    assert compute_new_attitude(30, 15) == 45


def test_negative_delta_on_existing_score():
    assert compute_new_attitude(30, -15) == 15


def test_zero_delta_preserves_current_score():
    """Delta of 0 is intentional — should return current_score unchanged."""
    assert compute_new_attitude(42, 0) == 42


def test_clamp_to_upper_bound():
    assert compute_new_attitude(90, 25) == 100   # clamped from 115
    assert compute_new_attitude(85, 15) == 100   # exactly at boundary


def test_clamp_to_lower_bound():
    assert compute_new_attitude(-80, -30) == -100  # clamped from -110
    assert compute_new_attitude(-75, -25) == -100  # exactly at boundary


def test_none_current_score_uses_zero_baseline():
    """New relation: delta applied to neutral baseline of 0."""
    assert compute_new_attitude(None, 25) == 25
    assert compute_new_attitude(None, -30) == -30


def test_no_clamp_needed():
    """When sum is within range, return exact result."""
    assert compute_new_attitude(80, -30) == 50
    assert compute_new_attitude(-90, 25) == -65
```

### 4b. Integration tests: `tests/test_sync/test_relation_parsing.py`

Update existing tests to include `attitude_delta` in mock LLM responses and verify computed attitudes.

**`test_parse_valid_relation_changes()` — rewrite:**

```python
def test_parse_valid_relation_changes():
    """LLM returns attitude_delta → validated correctly, attitude is computed."""
    tracker = RelationTypeTracker()

    with mock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = _mock_llm_response([
            {
                'action': 'create', 'target_name': 'Bob', 'relation': 'Ally',
                'attitude_delta': 15,
            },
            {
                'action': 'update', 'target_name': 'Carol', 'relation': 'Rival',
                'attitude_delta': -10,
            },
        ])

        entity = _make_entity(
            relations=[{'target_id': 999, 'relation': 'Acquaintance', 'attitude': 20}]
        )
        journal = _make_journal()
        index = {999: {'name': 'Carol'}}

        result = build_synopsis_proposal(1, entity, journal, index, relation_tracker=tracker)

    assert result is not None
    rels = result['relation_changes']
    assert len(rels) == 2

    # Bob is a new relation (no existing score), delta=15 → attitude=15
    bob_rel = next(r for r in rels if r['target_name'] == 'Bob')
    assert bob_rel['attitude'] == 15
    assert isinstance(bob_rel['attitude'], int)
    assert 'attitude_delta' not in bob_rel  # transient field, popped during processing

    # Carol's existing score is 20, delta=-10 → attitude=10
    carol_rel = next(r for r in rels if r['target_name'] == 'Carol')
    assert carol_rel['attitude'] == 10
```

**`test_relation_changes_preserves_extra_fields()` — rewrite:**

```python
def test_relation_changes_preserves_extra_fields():
    """attitude_delta and reason fields from LLM are handled correctly."""
    with mock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = _mock_llm_response([
            {
                'action': 'create',
                'target_name': 'Bob',
                'relation': 'Ally',
                'attitude_delta': 15,
                'reason': 'They helped Alice in battle.',
            },
        ])

        entity = _make_entity()
        journal = _make_journal()
        index = {}

        result = build_synopsis_proposal(1, entity, journal, index)

    rc = result['relation_changes'][0]
    assert rc['action'] == 'create'
    assert rc['target_name'] == 'Bob'
    assert isinstance(rc['attitude'], int) and -100 <= rc['attitude'] <= 100
    assert rc['reason'] == 'They helped Alice in battle.'
    assert 'attitude_delta' not in rc  # transient field, removed during processing
```

**Add new integration test: zero delta applied intentionally:**

```python
def test_zero_delta_is_intentional_not_ignored():
    """Delta of 0 means the LLM considered it and decided no change — attitude should be set."""
    with mock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = _mock_llm_response([
            {
                'action': 'update',
                'target_name': 'Carol',
                'relation': 'Rival',
                'attitude_delta': 0,  # intentional no-change
            },
        ])

        entity = _make_entity(
            relations=[{'target_id': 999, 'relation': 'Rival', 'attitude': -30}]
        )
        journal = _make_journal()
        index = {999: {'name': 'Carol'}}

        result = build_synopsis_proposal(1, entity, journal, index)

    rc = result['relation_changes'][0]
    assert rc['attitude'] == -30  # delta 0 applied: -30 + 0 = -30
```

**Add new integration test: unresolved target_name with delta:**

```python
def test_unresolved_target_name_still_applies_delta():
    """When target_name doesn't resolve (typo/hallucination), delta is still applied from baseline 0."""
    with mock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = _mock_llm_response([
            {
                'action': 'create',
                'target_name': 'Bobb',  # typo — doesn't match any entity in index
                'relation': 'Ally',
                'attitude_delta': 15,
            },
        ])

        entity = _make_entity()
        journal = _make_journal()
        index = {}  # no "Bobb" or "Bob" in index

        result = build_synopsis_proposal(1, entity, journal, index)

    rc = result['relation_changes'][0]
    assert rc['attitude'] == 15  # applied from baseline 0; reviewer can fix typo in UI
```

**Add new integration test: clamping at boundaries:**

```python
def test_attitude_clamped_at_upper_bound():
    """When current_score + delta > 100, clamp to 100."""
    with mock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = _mock_llm_response([
            {
                'action': 'update',
                'target_name': 'Carol',
                'relation': 'Ally',
                'attitude_delta': 25,
            },
        ])

        entity = _make_entity(
            relations=[{'target_id': 999, 'relation': 'Ally', 'attitude': 90}]
        )
        journal = _make_journal()
        index = {999: {'name': 'Carol'}}

        result = build_synopsis_proposal(1, entity, journal, index)

    rc = result['relation_changes'][0]
    assert rc['attitude'] == 100  # clamped from 115


def test_attitude_clamped_at_lower_bound():
    """When current_score + delta < -100, clamp to -100."""
    with mock.patch('kanka_wiki_updater.sync.synopsis_generator.chat_json') as mock_chat:
        mock_chat.return_value = _mock_llm_response([
            {
                'action': 'update',
                'target_name': 'Carol',
                'relation': 'Enemy',
                'attitude_delta': -30,
            },
        ])

        entity = _make_entity(
            relations=[{'target_id': 999, 'relation': 'Enemy', 'attitude': -85}]
        )
        journal = _make_journal()
        index = {999: {'name': 'Carol'}}

        result = build_synopsis_proposal(1, entity, journal, index)

    rc = result['relation_changes'][0]
    assert rc['attitude'] == -100  # clamped from -115
```

**`test_parse_no_relation_changes()` and `test_parse_empty_relation_changes()`:** No changes needed — no relation changes means no delta computation.

### 4c. Update `tests/test_review/test_review_web.py`

If any tests assert on string attitudes like `'distrust'`, update to expect integers computed from deltas. The exact value depends on the journal text and LLM mock output.

---

## 5. Review UI — No Changes Needed

The review web UI (`app.js`) renders `rc.attitude` as plain text:
```js
escapeJsHtml(rc.attitude || 'N/A')
```
This already works for both strings and numbers. Numeric values will render identically to string descriptors. No CSS or JS changes required.

---

## 6. Sync Engine — No Changes Needed

`sync_engine.py` passes `rc.get('attitude')` verbatim to `client.create_relation()` and `client.update_relation()`. Kanka's API accepts integers on its native scale (−100 to +100), so the clamped numeric values work directly. No code changes needed.

---

## Summary of Files Changed

| File | Action | Lines Changed (est.) |
|------|--------|---------------------|
| `kanka_wiki_updater/core/prompts.py` | Replace schema: remove `attitude`, keep only `attitude_delta`; add instruction text in SYSTEM_PROMPT | ~20 |
| `kanka_wiki_updater/sync/synopsis_generator.py` | Add `_rel_target()`, `_resolve_target_name()`, `_get_current_attitude()`, `compute_new_attitude()` helpers + override block in `build_synopsis_proposal()` | ~55 |
| `tests/test_sync/test_attitude_helpers.py` | **New file** — unit tests for all helper functions | ~90 |
| `tests/test_sync/test_relation_parsing.py` | Update mock LLM responses to include `attitude_delta`; update assertions; add zero-delta, unresolved-target, and clamping tests | ~60 |
| `tests/test_review/test_review_web.py` | Update any string-attitude assertions | TBD (depends on test count) |

### Files NOT Changed (confirmed no modifications needed)

- `requirements.txt` — no new dependencies
- `kanka_wiki_updater/sync/sync_engine.py` — passes attitude through verbatim, works with ints
- `kanka_wiki_updater/review/web/__init__.py` — route handlers pass attitude through unchanged
- `kanka_wiki_updater/review/web/static/js/app.js` — renders attitude as plain text, handles numbers fine

---

## Known Limitations

**Stale entity relations during batch processing.** When the sync pipeline processes multiple journals in a single run, each call to `build_synopsis_proposal()` receives an `entity` dict with relations data from the initial index build. If Journal 1 updates Alice→Bob's attitude via its delta, Journal 2's call still sees the *original* Bob attitude (not the one Journal 1 just set). The delta is applied against a stale baseline. This causes minor drift during long batch runs but is acceptable for now — the reviewer can spot and correct any over-aggressive shifts in the UI. A fix would require passing a shared mutable state dict through the pipeline, which is a separate refactor.

---

## Execution Order

1. **Update prompt** in `prompts.py` first (remove `attitude`, add `attitude_delta` + instruction text)
2. **Add helper functions** (`_rel_target()`, `_resolve_target_name()`, `_get_current_attitude()`, `compute_new_attitude()`) to `synopsis_generator.py`
3. **Write unit tests** for helpers in `tests/test_sync/test_attitude_helpers.py`
4. **Run unit tests**: `pytest tests/test_sync/test_attitude_helpers.py -v` — verify helpers work correctly
5. **Add override block** in `build_synopsis_proposal()` (connects LLM output to helper functions)
6. **Update integration tests** in `tests/test_sync/test_relation_parsing.py` with mock `attitude_delta` values and new edge-case tests
7. **Run full test suite**: `pytest tests/ -v` — verify nothing broke
8. **Manual smoke test**: run a sync on known journal entries, check that:
   - Review UI shows numeric attitudes (not strings)
   - Attitudes reflect delta + current score logic
   - Clamping works at boundaries
