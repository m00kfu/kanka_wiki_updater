# L3 — Magic numbers and shared string constants

**Source:** `.docs/maintainability-audit-2026-12-12.md` §2.3 L3. The audit's line
numbers have drifted (M3 moved the `sync_engine.py` matching literals into
`core/entity_match.py`; L2 cleanup touched synopsis_generator). Inventory below
re-verified against current `master` @ 83d3622.

**User decisions (2026-12-14):**
1. Thresholds → **named constants at their use-site modules** (no `core→sync` import for thresholds).
2. Regen provider branch → **`config.active_max_tokens()` helper** in `core/config.py`.
3. Scope → **audit scope only**: proposal kinds + proposal statuses + the flagged thresholds/multiplier. (Approval actions, job-lifecycle statuses, apply-result statuses explicitly OUT.)

## Context

Thresholds are inlined literals (tuning = grep for `0.8`/`5`/`0.6`/…); proposal
kinds (`'update'`/`'new_entity'`) and statuses (`'pending'`/`'applied'`/`'rejected'`)
are free strings across sync, review, core, and CLI — a typo silently misroutes
a proposal; and the regen path embeds `LLM_PROVIDER != 'gemini'` branch logic in
the pipeline. Goal: name everything, give the cross-module strings a single home
(`sync/sync_events.py`, which already hosts `ENTITY_STATUSES` + SSE events), and
lift the provider branch into config.

**Pure refactor — every constant keeps its exact current value; wire format
unchanged; zero behavior change.**

## Design

### 1. New constants in `sync/sync_events.py` (cross-module strings)

```python
PROPOSAL_TYPE_UPDATE = 'update'
PROPOSAL_TYPE_NEW_ENTITY = 'new_entity'
PROPOSAL_TYPES = (PROPOSAL_TYPE_UPDATE, PROPOSAL_TYPE_NEW_ENTITY)

PROPOSAL_STATUS_PENDING = 'pending'
PROPOSAL_STATUS_APPLIED = 'applied'
PROPOSAL_STATUS_REJECTED = 'rejected'
PROPOSAL_STATUSES = (PROPOSAL_STATUS_PENDING, PROPOSAL_STATUS_APPLIED, PROPOSAL_STATUS_REJECTED)
```

Comment must note these are distinct from `ENTITY_STATUSES` (per-entity sync
progress) — both contain `'pending'` but are different domains.

### 2. `core/config.py` — provider-branch helper

```python
def active_max_tokens() -> int:
    """Default max_tokens for the configured provider (Gemini has its own cap)."""
    return GEMINI_MAX_TOKENS if LLM_PROVIDER == 'gemini' else LLM_MAX_TOKENS
```

Reads the module-level compat globals (consistent with how consumers read
`config.LLM_PROVIDER` today; monkeypatch-friendly in tests).

### 3. Threshold constants at use-site modules

| Constant | File | Replaces |
|---|---|---|
| `SUBSTRING_MIN_LENGTH = 5` | `core/entity_match.py` | `len(needle) < 5` (:207) |
| `FUZZY_MATCH_CUTOFF = 0.8` | `core/entity_match.py` | `cutoff=0.8` (:239) |
| `FUZZY_MAX_CANDIDATES = 5` | `core/entity_match.py` | `n=5` in `get_close_matches` (:239) |
| `SUGGEST_FUZZY_RATIO = 0.6` | `sync/relation_types.py` | `ratio > 0.6` in `suggest_similar` (:320) |
| `JOURNAL_NAME_MAX_LENGTH = 120` | `sync/synopsis_generator.py` | `len(raw_name) > 120` (:234) |
| `INFO_LOSS_THRESHOLD = 0.65` | `sync/synopsis_generator.py` | function-local `_info_loss_threshold` (:574), promoted |
| `KNOWN_NAME_SHORT_THRESHOLD = 4` | `sync/synopsis_generator.py` | function-local `SHORT_THRESHOLD` (:798), promoted |
| `KNOWN_NAME_FUZZY_RATIO = 0.65` | `sync/synopsis_generator.py` | `ratio > 0.65` (:830) |
| `REGEN_TOKEN_MULTIPLIER = 2` | `sync/synopsis_generator.py` | `* 2` (:893) |

`INFO_LOSS_THRESHOLD` and `KNOWN_NAME_FUZZY_RATIO` are both `0.65` but serve
different purposes — **do not merge**. Same for the other fuzzy values
(0.8 / 0.6 / 0.65 / 0.6 are intentionally different).

Out of scope (already named, not flagged): `core/mentions.py`
`_DEFAULT_FUZZY_THRESHOLD = 0.84`, `_OVERLAP_ALLOWED_RATIO = 0.7`;
`_is_likely_plural` length guards (linguistic rules).

### 4. Regen call site (`synopsis_generator.py:893`)

```python
# before
regen_max = config.LLM_MAX_TOKENS * 2 if config.LLM_PROVIDER != 'gemini' else config.GEMINI_MAX_TOKENS * 2
# after
regen_max = REGEN_TOKEN_MULTIPLIER * config.active_max_tokens()
```

## Files to modify & replacement sites (verified current line numbers)

- **`sync/sync_events.py`** — add constants (design §1) + update module docstring list.
- **`core/config.py`** — add `active_max_tokens()` (design §2).
- **`core/entity_match.py`** — 3 threshold constants (§3).
- **`sync/relation_types.py`** — 1 constant (§3).
- **`sync/synopsis_generator.py`** — 5 constants (§3) + `:757` `'proposal_type': 'update'`, `:871` `ptype not in ('update', 'new_entity')` → `not in PROPOSAL_TYPES`, `:897` `ptype == 'new_entity'` dispatch, `:893` regen (§4). Import from `.sync_events`.
- **`sync/ingest_journal.py`** — `:169` `'new_entity'`, `:178`/`:310` `'pending'`, `:294` `'update'` (already imports sync_events at :50).
- **`sync/sync_engine.py`** — `:122` `== 'new_entity'`, `:176` `== 'update'`, `:210` `== 'new_entity'`, `:573` `== 'update'`. Leave `:563` `get('proposal_type', '?')` (display fallback).
- **`core/state.py`** — `:191` `== 'pending'`. Imports `PROPOSAL_STATUS_PENDING` from `sync.sync_events` — the one new core→sync import (precedent: `core/prompts.py:3`; `sync/__init__.py` is empty and sync_events is standalone, so no cycle).
- **`review/queue_manager.py`** — `:130` `== 'new_entity'`, `:158` assignment `'applied'`/`'rejected'` → `PROPOSAL_STATUS_APPLIED`/`PROPOSAL_STATUS_REJECTED`. Careful: the `status_value != 'rejected'` *comparison* at :158 is the approval-action domain (out of scope) — leave that literal.
- **`review/web/__init__.py`** — `:580` default `'update'`, `:734`/`:753`/`:1002`/`:1017` type defaults, `:738`/`:757`/`:1006`/`:1021` `'status': 'pending'` in SSE payloads. Already imports sync_events (:49-57). Values on the wire unchanged → **JS (`static/js/app.js`) untouched**.
- **`cli/revert.py`** — `:134,369,370,391,426` `== 'new_entity'` / `!= 'new_entity'` (same proposal_type contract the audit names; audit didn't enumerate this file but it's the identical domain, not scope creep).
- **`AGENTS.md`** — update the `sync_events.py` row: "Event constants + proposal kind/status constants + IngestCallbacks contract".
- **New test** `tests/test_sync/test_proposal_constants.py` — pin every new constant's exact value (wire-format regression guard) + `active_max_tokens()` for gemini vs other providers.

## Reuse

- `sync_events.ENTITY_STATUSES` — existing status-tuple precedent in the same module.
- `sync_orchestrator.py:149-152` — validation-against-tuple pattern (audit "strength #5").
- `core/mentions.py:40-42` — naming style for threshold constants.

## Steps

- [x] 0. gitnexus `impact()` on touched symbols (`resolve_entity_name`, `apply_proposal`, `regenerate_proposal`, `update_status`, `run_ingest`, `suggest_similar`) per AGENTS.md; record blast radius (expected LOW — literal-for-constant swaps). Warn if HIGH/CRITICAL.
- [x] 1. Add proposal kind/status constants to `sync_events.py`.
- [x] 2. Add `config.active_max_tokens()`.
- [x] 3. Add threshold constants (entity_match, relation_types, synopsis_generator).
- [x] 4. Replace literals: sync/ modules → review/ → core/ → cli/.
- [x] 5. Update AGENTS.md sync_events row.
- [x] 6. Add `tests/test_sync/test_proposal_constants.py`.
- [x] 7. Grep sweep: zero stray flagged literals left in `kanka_wiki_updater/` (excl. tests/JS/comments).
- [x] 8. `ruff check . && ruff format . && pytest`; gitnexus `detect_changes()` (compare vs master) — confirm only expected symbols touched.

## Verification

- `pytest` green — existing tests must pass **untouched** (values identical).
- `ruff check .` clean.
- Grep sweep: `grep -rn "'new_entity'\|'pending'\|'applied'\|'rejected'" kanka_wiki_updater/` shows hits only inside `sync_events.py` definitions, out-of-scope domains (job statuses, approval actions, entity progress), and comments.
- Manual smoke: `python -m kanka_wiki_updater.review.web` → New/Reviewed/Sync tabs render proposal kinds/statuses correctly (regression check only — wire values identical).
- `detect_changes()` scope matches the file list above.