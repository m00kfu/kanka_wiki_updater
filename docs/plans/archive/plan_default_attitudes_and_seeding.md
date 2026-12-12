# Plan: Seed Default Relation Types & Attitudes

## Goal

Automatically populate `known_relation_types.json` with a universal set of common RPG relation types on first run (when the persistence file doesn't exist). Also wire up the orphaned `default_attitudes.py` to replace hardcoded attitude baselines in prompts.

---

## Step 1: Define default seed data in `relation_types.py`

**File:** `kanka_wiki_updater/sync/relation_types.py`

Add a new constant at module level (after existing constants, before `_data_dir()`):

```python
# ---------------------------------------------------------------------------
# Default relation types — seeded on first run when no persistence exists
# ---------------------------------------------------------------------------

DEFAULT_RELATION_TYPES: frozenset[str] = frozenset({
    # Symmetric / bidirectional
    'ally', 'allies', 'enemy', 'enemies', 'rival', 'rivals',
    'nemesis', 'nemesises', 'friend', 'friends', 'foe', 'foes',
    'opponent', 'opponents', 'comrade', 'comrades',
    'sibling', 'siblings', 'spouse', 'spouses',
    'partner', 'partners', 'coworker', 'coworkers',
    'teammate', 'teammates',

    # Asymmetric / inverse pairs (both directions seeded)
    'parent', 'child', 'mother', 'father', 'son', 'daughter',
    'brother', 'sister', 'grandparent', 'grandchild',
    'uncle', 'aunt', 'nephew', 'niece',
    'master', 'servant', 'employer', 'employee',
    'teacher', 'student', 'mentor', 'mentee',
    'guardian', 'ward',

    # Additional common types
    'lover', 'fiancee', 'crush', 'ex', 'betrothed',
    'betrayer', 'traitor', 'assassin', 'kidnapper', 'slayer',
    'apprentice', 'patron', 'client', 'healer', 'bodyguard',
    'spy', 'informant', 'member of', 'leader of', 'founder',
    'lieutenant', 'subordinate',
    'blood oath', 'familiar', 'cursed by', 'blessed by',
    'owes favor', 'indebted to', 'rescued by',
})
```

---

## Step 2: Add `seed_defaults()` method to `RelationTypeTracker`

**File:** `kanka_wiki_updater/sync/relation_types.py`

Add a new public method on the class (after existing methods):

```python
def seed_defaults(self) -> bool:
    """Seed known_types with DEFAULT_RELATION_TYPES if currently empty.

    Returns True if seeding occurred, False if types were already present.
    Does NOT call save() — caller decides when to persist.
    """
    if self.known_types:
        return False  # already has data
    for label in DEFAULT_RELATION_TYPES:
        self.add_type(label)
    return True
```

---

## Step 3: Add `ensure_seeded()` module-level helper

**File:** `kanka_wiki_updater/sync/relation_types.py`

Add at module level (after the class definition):

```python
def ensure_seeded(data_dir: str | None = None) -> bool:
    """Seed default relation types only when the persistence file doesn't exist.

    If the file exists (even if empty or {}), do nothing — respect that this
    campaign has already been initialized and may have custom types.

    Returns True if seeding was performed, False otherwise.
    Safe to call multiple times — idempotent.
    """
    tracker = RelationTypeTracker(data_dir=data_dir)
    persistence_path = os.path.join(tracker._data_dir(), 'known_relation_types.json')
    if not os.path.exists(persistence_path):
        # File doesn't exist → seed defaults and save
        tracker.seed_defaults()
        tracker.save()
        return True
    # File exists (even empty) → leave as-is
    return False
```

Seeding behavior by scenario:

| Scenario | Behavior |
|----------|----------|
| Fresh install (no JSON file) | Seed defaults + save → returns `True` |
| File exists with data | No-op → returns `False` |
| File exists but empty `{}` | No-op, leave as-is → returns `False` |

---

## Step 4: Call `ensure_seeded()` at module import time in `queue_manager.py`

**File:** `kanka_wiki_updater/review/queue_manager.py`

At the top of the file, after existing imports (around line 10–15):

```python
from kanka_wiki_updater.sync.relation_types import ensure_seeded
```

Then at module level, right before or alongside the `_tracker = RelationTypeTracker()` line (~line 43), add:

```python
# Seed default relation types on first run (when persistence file is missing)
ensure_seeded()
_tracker = RelationTypeTracker()  # will reload with seeded data
```

This ensures that by the time any code accesses `_tracker`, it already has defaults populated and persisted.

---

## Step 5: Wire up `default_attitudes.py` into prompts

**File:** `kanka_wiki_updater/core/prompts.py`

1. **Import** at top of file:
   ```python
   from kanka_wiki_updater.sync.default_attitudes import attitude_guidance_text
   ```

2. **Replace the hardcoded attitude baselines block** in `RELATION_SYSTEM_PROMPT`:

   Find the current hardcoded list (around line ~60):
   ```
   Attitude Baselines:
   -80: captor of, mortal enemy, nemesis
   ...
   +85: devoted follower, spouse, sworn protector
   ```

   Replace with a dynamic injection using an f-string placeholder:
   ```python
   RELATION_SYSTEM_PROMPT = f"""\
   ...

   Attitude Baselines (for reference when estimating delta):
   {attitude_guidance_text()}

   ...
   """
   ```

---

## Step 6: Update `default_attitudes.py` to be importable and clean

**File:** `kanka_wiki_updater/sync/default_attitudes.py`

Ensure the module is self-contained and `attitude_guidance_text()` returns a nicely formatted string suitable for injection into an LLM prompt. The existing implementation should work as-is, but verify:
- No circular imports (it currently has none)
- Output uses consistent formatting matching what's expected in prompts
- All 18 entries from `DEFAULT_ATTITUDES` are present

---

## Step 7: Add tests

### File: `tests/test_sync/test_relation_types.py` — add new test block

```python
# ---------------------------------------------------------------------------
# Default seeding (Phase: default relation types)
# ---------------------------------------------------------------------------


def test_seed_defaults_populates_empty_tracker(tmp_path):
    """seed_defaults() fills known_types when empty."""
    t = RelationTypeTracker(data_dir=str(tmp_path))
    assert t.seed_defaults() is True
    assert len(t.known_types) == len(DEFAULT_RELATION_TYPES)


def test_seed_defaults_noop_when_populated():
    """seed_defaults() returns False and does nothing if types exist."""
    t = RelationTypeTracker()
    t.add_type('Ally')
    assert t.seed_defaults() is False


def test_ensure_seeded_creates_persistence_file(tmp_path):
    """ensure_seeded() saves to disk when file is missing."""
    path = tmp_path / 'known_relation_types.json'
    ensure_seeded(data_dir=str(tmp_path))
    assert path.exists()
    data = json.loads(path.read_text())
    assert len(data['known_types']) == len(DEFAULT_RELATION_TYPES)


def test_ensure_seeded_skips_existing_file():
    """ensure_seeded() does nothing when file already exists."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, 'known_relation_types.json')
        # Create empty file to simulate existing persistence
        Path(path).write_text('{}')

        result = ensure_seeded(data_dir=tmpdir)
        assert result is False
        data = json.loads(Path(path).read_text())
        assert data == {}  # unchanged


def test_ensure_seeded_idempotent():
    """Calling ensure_seeded twice does not double-seed."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as tmpdir:
        result1 = ensure_seeded(data_dir=tmpdir)
        assert result1 is True

        # Second call should be a no-op (file now exists)
        result2 = ensure_seeded(data_dir=tmpdir)
        assert result2 is False


def test_attitude_guidance_text_format():
    """attitude_guidance_text() returns non-empty, multi-line string."""
    from kanka_wiki_updater.sync.default_attitudes import attitude_guidance_text
    text = attitude_guidance_text()
    assert isinstance(text, str)
    assert len(text) > 50
    # Should contain at least one baseline entry
    assert '+15' in text or '-80' in text
```

### File: `tests/test_sync/test_relation_parsing.py` — add new test

```python
def test_prompt_includes_dynamic_attitude_guidance():
    """RELATION_SYSTEM_PROMPT uses attitude_guidance_text() output."""
    from kanka_wiki_updater.core.prompts import RELATION_SYSTEM_PROMPT
    from kanka_wiki_updater.sync.default_attitudes import DEFAULT_ATTITUDES

    # The prompt should contain at least one baseline entry
    for score in DEFAULT_ATTITUDES:
        if score not in RELATION_SYSTEM_PROMPT:
            pytest.fail(f"Expected attitude baseline '{score}' in RELATION_SYSTEM_PROMPT")
```

---

## Step 8: Verify no regressions

Run the full relation-related test suite:
```bash
pytest tests/test_sync/test_relation_types.py \
       tests/test_sync/test_relation_reciprocals.py \
       tests/test_sync/test_relation_parsing.py -v
```

Also run a quick import smoke test to ensure `queue_manager` loads without errors (since we're calling `ensure_seeded()` at module level):
```bash
python3 -c "from kanka_wiki_updater.review.queue_manager import _tracker; print(len(_tracker.known_types))"
```

---

## Summary of Changes by File

| File | Change Type | Lines Changed (est.) |
|------|-------------|---------------------|
| `relation_types.py` | Add `DEFAULT_RELATION_TYPES`, `seed_defaults()`, `ensure_seeded()` | ~40 |
| `queue_manager.py` | Import + call `ensure_seeded()` at module level | ~5 |
| `prompts.py` | Replace hardcoded attitude list with `attitude_guidance_text()` call | ~15 |
| `default_attitudes.py` | Minor cleanup (verify formatting) | 0–5 |
| `test_relation_types.py` | Add seeding tests + import `DEFAULT_RELATION_TYPES` | ~60 |
| `test_relation_parsing.py` | Add prompt injection test | ~10 |
