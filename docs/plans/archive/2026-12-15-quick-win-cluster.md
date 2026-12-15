# Quick-Win Cluster — 2026-12-15

Five small, isolated guard/log/fixture fixes from
`.docs/maintainability-audit-2026-12-15.md` §2 (items 3, 4, 10, 11, 18).
Each is independent; they can land in one commit or five. No behavior change
for valid inputs — every change either adds a guard, surfaces a swallowed
error, or closes a test-isolation leak.

Baseline: `ruff check` clean · pytest 877 passed / 17 skipped.

---

## Step 0 — Impact analysis (gitnexus, per AGENTS.md)

Before touching code, run `impact({target, direction: "upstream"})` for:

- `_apply_relation_change` / `apply_proposal` (`kanka_wiki_updater/sync/sync_engine.py`)
- `_regenerate_new_entity` / `regenerate_proposal` (`kanka_wiki_updater/sync/synopsis_generator.py`)
- `add_known_relation_type` / `_get_tracker` (`kanka_wiki_updater/review/queue_manager.py`)

Expected blast radius: small and test-covered (relation-apply paths are covered
by `tests/test_sync/test_sync_engine_refactor.py`,
`test_sync_engine_relation_results.py`, `test_sync_engine_guard.py`; queue
manager by `tests/test_review/`). Report risk level before editing; abort and
re-scope if anything returns HIGH/CRITICAL.

---

## Item 3 — Reverse-relation fallthrough (audit M2, sync)

**File:** `kanka_wiki_updater/sync/sync_engine.py:359-363` (inside
`_apply_relation_change`, `:230-476`)

**Problem:** when `has_reverse_same_type` is true, the code appends an
explanatory note to `result['notes']` and then **falls through** to
`client.create_relation(...)`, which Kanka rejects with 409 — a guaranteed
failing API call whose error replaces the clear note in the user-facing output.

**Fix:** after appending the note, return early instead of falling through.
Follow the self-relation guard pattern directly below (`:366-373`):

```python
if has_reverse_same_type:
    result['notes'].append(...)          # keep existing note text
    result['status'] = 'noop'
    result['message'] = (
        f'Skipped {action} relation -> {target_name}: '
        f"'{proposed_relation}' already exists in the opposite direction."
    )
    return result
```

Use `'noop'` (not `'skipped'`): the desired end state already holds — the
relation exists, just mirrored — so this is informational, not a warning.
Do **not** call `_record_relation_result` (nothing was mutated; revert
tooling must stay clean).

**Tests:** extend `tests/test_sync/test_sync_engine_refactor.py` (or add a
focused test): mock client with an existing reverse same-type relation; assert
(a) `create_relation` is **not** called, (b) result `status == 'noop'`,
(c) the note is present, (d) `relation_results` on the proposal is unchanged.
Grep first for any existing test asserting the 409 fallthrough behavior —
none found as of writing (`grep -rn "opposite direction" tests/` is empty).

---

## Item 4 — `_regenerate_new_entity` known-name dedup (audit S-N3, sync)

**File:** `kanka_wiki_updater/sync/synopsis_generator.py:1081-1087`

**Problem:** known names for the new-entity prompt are built by looping over
only `('characters', 'locations')` with a bare `except Exception: pass` —
API failures are silent, and organizations/creatures are never scanned, so
regeneration can re-propose an entity that already exists as an
organization/creature.

**Fix:** replace the hand-rolled loop with the shared index:

```python
index = build_entity_index(client)   # already imported at synopsis_generator.py:32
known_names = [e['name'] for e in index.values() if e.get('name')]
```

`core.entity_match.build_entity_index` (`kanka_wiki_updater/core/entity_match.py:85`)
covers all four kinds and tolerates per-kind failures (it reports them rather
than swallowing silently). Keep the `sorted(...) or '(none yet)'` formatting in
the prompt call unchanged.

**Trade-off note:** this adds one paginated index build per new-entity
regeneration. Regeneration is a rare, user-triggered action that already makes
several API calls (journal fetch, entity fetch), so this is acceptable; the
follow-up audit item 5 (route the regen path through the TTL-cached
`_shared_entity_index`) will remove the cost later. Do not expand scope here.

**Tests:** new test in `tests/test_synopsis_generator_steps.py` style or a
small focused file: mock client whose `get_organizations` returns an entity
named "Gorth"; assert the regeneration prompt's known-names list contains
"Gorth". Plus one test that a failing kind list does not abort regeneration.

---

## Item 10 — `add_known_relation_type` return lie (audit M7, review)

**File:** `kanka_wiki_updater/review/queue_manager.py:242-257`

**Problem:** docstring promises "False if empty/invalid" but the body always
`return True`. `RelationTypeTracker.add_type` (`relation_types.py:177-182`)
already no-ops on empty labels, so the DB is safe — only the return value lies.

**Fix:** guard before touching the tracker:

```python
def add_known_relation_type(label: str) -> bool:
    if not label or not label.strip():
        return False
    _get_tracker().add_type(label.strip())
    _get_tracker().save()
    return True
```

(Check the caller in `routes_meta.py` — if it currently ignores the return,
optionally surface a 400 for empty labels while we're there; keep it minimal.)

**Tests:** in `tests/test_review/`: `add_known_relation_type('')` and
`add_known_relation_type('   ')` return `False` and leave `known_types`
unchanged; a valid label still returns `True` and increments.

---

## Item 11 — `_get_tracker` swallows seeding errors (audit M8, review)

**File:** `kanka_wiki_updater/review/queue_manager.py:32-42`

**Problem:** `except Exception:` around `ensure_seeded()` + `load()` silently
falls back to a fresh tracker — a corrupt DB looks identical to a fresh one,
losing approved-type counts with no trace.

**Fix:** keep the resilient fallback but make it visible:

1. Add `import logging` + `logger = logging.getLogger(__name__)` at the top of
   `queue_manager.py` (module currently has no logger).
2. In the except branch: `logger.warning('queue_manager: tracker seeding/load failed; starting fresh: %s', e)`
   before constructing the fallback tracker.

Do **not** re-raise — the web layer should still serve requests with a fresh
tracker; this is a visibility fix, not a fail-fast change.

**Tests:** none required for the log line itself; optionally patch
`ensure_seeded` to raise and assert a tracker is still returned.

---

## Item 18 — conftest token leak (audit cross-cutting, tests)

**File:** `tests/conftest.py:25-35` (`mock_env` fixture)

**Problem:** `os.environ.setdefault('KANKA_TOKEN', 'test-token')` inherits a
real exported `KANKA_TOKEN` from the developer's shell — tests could run
against (or leak) a live credential.

**Fix:** use session-scoped `monkeypatch.setenv`, which overrides unconditionally
and restores the original env at teardown:

```python
@pytest.fixture(autouse=True, scope='session')
def mock_env(monkeypatch):
    monkeypatch.setenv('KANKA_TOKEN', 'test-token')
    monkeypatch.setenv('KANKA_CAMPAIGN_ID', '1')
    ...
```

Keep the existing `config.GENERATE_RELATIONS = True` line as-is (it mutates the
module, not the env). Order stays: set env first, import config after — same as
today. Verify nothing reads `KANKA_TOKEN` at conftest import time (it doesn't;
the only import of `config` happens inside the fixture body).

**Tests:** the full suite is the test — if any test depended on an inherited
real token, it will now fail loudly, which is the point.

---

## Verification (all items)

```bash
ruff check . && ruff format --check .
pytest tests/test_sync/test_sync_engine_refactor.py tests/test_sync/ \
       tests/test_review/ tests/ -q        # or just: pytest -q
```

Full suite must stay green (expect 877 + new tests passed). Then run
`detect_changes()` (gitnexus) before committing to confirm the affected symbol
set matches the five items above.

## Out of scope

- Item 2 (`_apply_relation_change` decomposition) — separate plan.
- Item 5 (regen TTL-cache) — noted as follow-up in item 4, not done here.
- Any frontend changes.