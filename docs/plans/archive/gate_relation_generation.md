# Plan: Gate Relation Generation Behind `.env` Setting

## Goal

Add an optional `GENERATE_RELATIONS` setting so users can run synopsis generation without relation extraction. No code is removed — the existing logic is simply gated behind a conditional. Default is enabled (backward compatible).

---

## Files to Modify (3 files)

| File | Change |
|---|---|
| `kanka_wiki_updater/core/config.py` | Add new env var `GENERATE_RELATIONS` with default-true semantics |
| `.env.example` | Document the new optional setting |
| `kanka_wiki_updater/sync/synopsis_generator.py` | Wrap Call 2 block (lines ~603–701) in a conditional gate |

---

## Step 1 — Add config option (`config.py`)

**Location:** After the existing `JOURNAL_BATCH_LIMIT` block (~line 98), before the `DATA_DIR` section.

```python
# Whether to generate relation suggestions during synopsis generation.
# Set to "false" or "0" to skip relation extraction entirely (synopsis-only mode).
_raw_relations = os.environ.get('GENERATE_RELATIONS', '').strip()
if _raw_relations:
    GENERATE_RELATIONS = _raw_relations.lower() not in ('false', '0', '')
else:
    GENERATE_RELATIONS = True  # backward-compatible default
```

This follows the existing "optional / empty → typed" pattern used by `JOURNAL_BATCH_LIMIT` and `SESSION_JOURNAL_TYPES`. When unset, defaults to `True` (backward compatible). Setting it to `"false"` or `"0"` disables relations.

---

## Step 2 — Document in `.env.example`

Add after the existing optional overrides section:

```
# Set to "false" or "0" to skip relation extraction (synopsis-only mode)
# GENERATE_RELATIONS=true
```

---

## Step 3 — Gate Call 2 in `build_synopsis_proposal()` (`synopsis_generator.py`)

**Location:** Line ~603, wrapping the entire Call 2 block through line ~701.

### 3a — Wrap the LLM call

Replace the current code starting at:
```python
    # ── Call 2: Relation extraction (independent of synopsis result) ─
    try:
        relation_result = chat_json(RELATION_SYSTEM_PROMPT, user_prompt, max_tokens=max_tokens)
    except LLMError as e:
        ...
```

With:
```python
    # ── Call 2: Relation extraction (independent of synopsis result) ─
    if config.GENERATE_RELATIONS:
        try:
            relation_result = chat_json(RELATION_SYSTEM_PROMPT, user_prompt, max_tokens=max_tokens)
        except LLMError as e:
            print(f'  ! LLM error for {entity["name"]} (relations): {e}', file=sys.stderr)
            # Don't fail the whole proposal — relations are optional.
            relation_result = {}
        except Exception as e:
            print(f'  ! Error calling LLM for {entity["name"]} (relations): {e}', file=sys.stderr)
            relation_result = {}

    raw_proposed = synopsis_result.get('updated_entry', '') or entity['entry']
```

### 3b — Wrap the validation + attitude delta + reciprocal generation block

Wrap lines ~643–701 (starting at `# Parse and validate relation_changes` through the final `if relation_tracker:` enrichment block) in:

```python
    if config.GENERATE_RELATIONS:
        # Parse and validate relation_changes from the *separate* relation LLM call
        ...  [all existing validation/attitude/reciprocal code unchanged]

    return {
```

**Net effect:** When `GENERATE_RELATIONS=false`, `relation_result` stays `{}` (the default set earlier in the function), and all downstream relation processing is skipped. The synopsis text generation (Call 1) runs normally. No code is removed — just gated behind an `if`.

---

## Step 4 — Verify no regressions

- Run existing tests: `python -m pytest tests/` — the gate defaults to `True`, so all existing test behavior should be unchanged.
- Quick smoke check that setting `GENERATE_RELATIONS=false` in `.env` skips relation-related print statements and produces proposals with empty `relation_changes`.
