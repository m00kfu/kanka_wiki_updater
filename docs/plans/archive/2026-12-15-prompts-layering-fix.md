# Fix `core/prompts.py` → `sync` layering inversion (audit item N1)

## Context

The 2026-12-14 maintainability audit (`.docs/maintainability-audit-2026-12-14.md`,
finding **N1**, P1) flags the one unfixed core finding:

- `core/prompts.py:3` imports `kanka_wiki_updater.sync.default_attitudes` — a
  **layering inversion**: `core` must not depend on `sync`.
- `RELATION_SYSTEM_PROMPT` is baked at module load via
  `_RELATION_SYSTEM_PROMPT_TEMPLATE.replace('{ATTITUDE_GUIDANCE_PLACEHOLDER}',
  attitude_guidance_text())` (`core/prompts.py:175-178`).

Audit's suggested fix: "move the data module into `core/` or build the prompt
lazily." `sync/default_attitudes.py` is a pure static data module (a
`DEFAULT_ATTITUDES` dict + `attitude_guidance_text()` formatter) with **zero**
sync dependencies — it genuinely belongs in `core/`. Moving it fixes the
inversion at the source; no lazy-prompt machinery needed.

**Constraint:** relation dev is ON HOLD and live relation code must not be
removed — this is a pure file move + import updates, no behavior change, no
deletion. `DEFAULT_ATTITUDES` content is untouched.

## Current import graph (verified)

Importers of `sync.default_attitudes` / `attitude_guidance_text` /
`DEFAULT_ATTITUDES`:
- `kanka_wiki_updater/core/prompts.py:3` (the inversion)
- `tests/test_sync/test_relation_parsing.py:419`
- `tests/test_sync/test_relation_types.py:548`

Importers of `core.prompts` (unchanged by this plan):
- `kanka_wiki_updater/sync/synopsis_generator.py:43-49` (5 prompt constants)

`RELATION_SYSTEM_PROMPT` consumers: `synopsis_generator.py:658,723` — API stays
identical (module-level constant), so no caller changes.

## Approach

**Move `sync/default_attitudes.py` → `core/default_attitudes.py`** and update
the three importers. Clean move, no compat shim (consistent with the project's
L7 precedent of removing dual-import fallback branches). `RELATION_SYSTEM_PROMPT`
stays a module-level baked constant in `core/prompts.py` — the bake remains,
but now core→core, which is fine.

## Files to modify

- `kanka_wiki_updater/sync/default_attitudes.py` → **move** to
  `kanka_wiki_updater/core/default_attitudes.py` (content unchanged)
- `kanka_wiki_updater/core/prompts.py:3` — import from `core.default_attitudes`
- `tests/test_sync/test_relation_parsing.py:419` — import path update
- `tests/test_sync/test_relation_types.py:548` — import path update
- `AGENTS.md` — package-layout tree entry (move `default_attitudes.py` line
  from `sync/` to `core/`) and module-table row path

## Reuse

- No new code. `attitude_guidance_text()` and `DEFAULT_ATTITUDES` reused as-is.

## Steps

- [x] 1. Run GitNexus `impact({target: "attitude_guidance_text", direction: "upstream"})`
  to confirm the blast radius matches the grep above (expected: prompts.py +
  2 test files only; LOW risk).
- [x] 2. `git mv kanka_wiki_updater/sync/default_attitudes.py
  kanka_wiki_updater/core/default_attitudes.py` (content unchanged).
- [x] 3. Update `core/prompts.py:3` import to
  `from kanka_wiki_updater.core.default_attitudes import attitude_guidance_text`.
- [x] 4. Update the two test import sites (`test_relation_parsing.py:419`,
  `test_relation_types.py:548`).
- [x] 5. Update `AGENTS.md`: package-layout tree + module table row for
  `default_attitudes.py`.
- [x] 6. Run GitNexus `detect_changes()` to verify only expected symbols/flows
  are affected.

## Verification

- `ruff check .` clean.
- `pytest` — full suite passes (816 passed / 17 skipped baseline); the two
  relation-parsing/type tests still assert the same guidance text.
- `python -c "from kanka_wiki_updater.core.prompts import RELATION_SYSTEM_PROMPT;
  assert 'attitude' in RELATION_SYSTEM_PROMPT.lower()"` — prompt still bakes.
- Grep confirms no remaining `sync.default_attitudes` references in
  `kanka_wiki_updater/`.
