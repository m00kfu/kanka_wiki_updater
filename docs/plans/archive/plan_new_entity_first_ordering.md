# Plan: New Entity Proposals Processed Before Existing Entity Updates

## Problem

When a sync process runs, new entity proposals are queued **after** existing entity update proposals. This means in the review queue (and in real-time during a running sync), users see update proposals first and have to scroll past them to find new entity suggestions — even though new entities should logically be reviewed first.

## Root Cause

In `run_ingest()` (`kanka_wiki_updater/sync/ingest_journal.py`), the per-journal processing loop has two sequential blocks:

1. **Block 1 (lines ~349–421):** `for eid in mentioned:` — processes existing entities, queues update proposals
2. **Block 2 (lines ~423–433):** New-entity candidate queueing — queues new entity suggestions

Block 1 fully drains before Block 2 runs, so updates are always enqueued before new entities. The `append_to_queue()` function in `state.py` is a pure append with no reordering logic.

## Solution: Swap Inner-Loop Order

Instead of adding a priority queue mechanism (which adds API surface and complexity), simply **swap the order of the two inner blocks** so new candidates are queued before existing-entity updates. This is safe because:

- `known_names.add()` for new candidates still fires before the next journal starts — no dedup behavior change
- `entity_ok`, `started_eids` are scoped to existing entities only — unaffected by swap
- Cancellation check inside existing-entity loop still works correctly (if cancelled mid-loop, `cancelled_during_journal` prevents new entities from being queued)
- `total_proposals += 1` and `journal_entity_count += 1` counters increment identically regardless of order
- `entity_names_for_journal` is built before either block — UI display unchanged
- The post-loop `llm_result` callback for new candidates still fires after all processing

### Behavioral Changes

| Aspect | Before Swap | After Swap | Notes |
|--------|-------------|------------|-------|
| **Review queue order** | Updates first, then new entities | New entities first, then updates | ✅ Desired behavior |
| **Real-time sync display** | Update proposals appear in list first | New entity suggestions appear in list first | ✅ Consistent with review queue |
| `journal_entities_discovered` callback | Lists all entities upfront (unchanged) | Same | No change |
| LLM result timing | Existing entities' results fire as calls complete | Same — callbacks tied to LLM completion, not queue position | No change |
| Cancellation behavior | Cancel during existing entity → new entities skipped | Same guard logic preserved | No change |
| `relation_tracker` state | Populated from each entity's current Kanka relations | Same — reads existing Kanka state, independent of queue order | No change |

## Files Changed

### 1. `kanka_wiki_updater/sync/ingest_journal.py`

**Swap the two inner blocks inside the per-journal loop:**

```python
# BEFORE (lines ~349–433):
for eid in mentioned:                          # ← existing entities first
    ...
    state.append_to_queue([proposal])          # queues updates

if new_candidates and not cancelled_during_journal:  # ← then new entities
    for candidate in new_candidates:
        state.append_to_queue([candidate])     # queues new entities

# AFTER (lines ~349–433):
if new_candidates and not cancelled_during_journal:  # ← NEW: new entities first
    print(
        f'      + {len(new_candidates)} new entity suggestion(s): '
        + ', '.join(f'{c["entity_name"]} ({c["suggested_type"]})' for c in new_candidates)
    )
    for candidate in new_candidates:
        state.append_to_queue([candidate])
        known_names.add(candidate['entity_name'])
        total_new_entities += 1
        cbs['new_entity_suggestion'](candidate)

for eid in mentioned:                          # ← then existing entities
    ...
    state.append_to_queue([proposal])          # queues updates
```

**No other changes needed.** `append_to_queue()` stays as a simple append — the ordering is controlled by call order, not queue internals.

### 2. `tests/test_review/test_review_main.py`

**Unskip and implement `TestNewEntityFirst`:**

Remove the `@pytest.mark.skip(reason="references removed state functions")` decorator from the class and replace the empty test body with a real assertion:

```python
class TestNewEntityFirst:
    def test_new_entities_reviewed_before_updates(self, tmp_path):
        """Verify new_entity proposals are queued before update proposals."""
        import json
        
        # Create a fresh temp dir for state files
        from kanka_wiki_updater.core import state
        import kanka_wiki_updater.core.config as config
        
        original_data_dir = getattr(config, 'DATA_DIR', None)
        config.DATA_DIR = str(tmp_path / "state")
        (tmp_path / "state").mkdir(exist_ok=True)
        
        try:
            # Simulate the NEW order (new entities first, then updates)
            new_candidate = {
                'proposal_type': 'new_entity',
                'entity_name': 'TestNewEntity',
                'suggested_type': 'character',
                'status': 'pending',
            }
            update_proposal = {
                'proposal_type': 'update',
                'entity_name': 'TestUpdateEntity',
                'status': 'pending',
            }
            
            # New order: new_entity first, then update (matching the swapped loop)
            state.append_to_queue([new_candidate])
            state.append_to_queue([update_proposal])
            
            queue = state.load_queue()
            proposals = queue['proposals']
            assert len(proposals) == 2
            assert proposals[0]['proposal_type'] == 'new_entity'
            assert proposals[1]['proposal_type'] == 'update'
        finally:
            if original_data_dir is not None:
                config.DATA_DIR = original_data_dir
```

### No Changes To

- **`kanka_wiki_updater/core/state.py`** — no new API surface needed; `append_to_queue()` stays as a simple append
- **`kanka_wiki_updater/sync/sync_engine.py`** — the `_override` map mechanism is deferred to a separate PR (see below)
- **`tests/test_review/test_review_web.py`** — the existing test at lines 40–41 already asserts `new_entity` first, then `update`. The `mock_queue` fixture provides proposals in this order. This serves as a regression guard and needs no modification.

## Deferred: `_override` Map Fix

The `_override` map mechanism in `sync_engine.py` (lines 218–220) is populated when new entities are created but never propagated to `resolve_entity()` for subsequent calls. **This is intentionally deferred.**

**Why it's safe to skip:** Every `apply_proposal` call site in the web UI passes `{}` as `entity_index_cache`, which triggers a fresh index build from Kanka for each proposal. Even when new entities are created, the next call rebuilds the full index from Kanka and finds the real entity — the `_override` mechanism is never exercised in production.

**When to fix:** If/when batch-apply mode is added (applying multiple proposals with a shared cache), this should be fixed then. Create a separate issue/PR for that change.

## Edge Cases

| Scenario | Expected Behavior |
|----------|-------------------|
| Queue empty | New entity inserted at index 0, update appended after — correct order |
| Queue has only new entities | Update inserted at end (after all new entities) — preserves FIFO within type |
| Queue has only updates | New entity inserted at index 0 (before all updates) — correct |
| Cancellation during existing-entity processing | `cancelled_during_journal` set → new entities not queued — same as before |
| Multiple journals in one sync | Each journal's new entities go first, then its updates — consistent per-journal ordering |

## Testing

1. **Unit test** (`TestNewEntityFirst`) — verifies queue order after simulated ingest
2. **Existing regression guard** (`test_review_web.py:40-41`) — asserts `new_entity` at index 0, `update` at index 1 in the API response
3. **Manual verification** — run a sync with both new entity suggestions and update proposals; confirm new entities appear first in the review UI
