# Plan: Add LLM-Driven Relation-Label Suggestion & Validation

## Core Insight

The existing pipeline already handles relation add/update/delete end-to-end (UI → queue → sync → Kanka). What's missing is **awareness** of what relation types are already established in the campaign, and a way to **flag when the LLM proposes something genuinely new**. This plan adds that awareness at three layers: prompt engineering, server-side validation, and review UI.

---

## Phase 1 (Early): Thin Tracker + Backward-Compatible Enrichment

**New file:** `kanka_wiki_updater/sync/relation_types.py`

A minimal `RelationTypeTracker` class — just enough to store known types and do lookups. Full scraping comes later.

```python
class RelationTypeTracker:
    """Tracks known relation types per campaign."""
    
    def __init__(self, data_dir=None):
        self.known_types: dict[str, int] = {}  # label -> count
        self.data_dir = data_dir
    
    def load(self) -> None:
        """Load from persistent file (data/known_relation_types.json).
        Falls back to empty set if file doesn't exist."""
    
    def save(self) -> None:
        """Persist known_types + type_counts to disk."""
    
    def enrich_proposals(self, proposals: list[dict]) -> list[dict]:
        """Backward-compatible enrichment.
        
        For each proposal's relation_changes, add:
          - _type_status: "known" | "new_suggested"
          - similar_types: list[str] (from suggest_similar())
        
        Proposals loaded from disk that lack these fields get them populated.
        Existing proposals continue to work after upgrade — no breakage.
        """
    
    def add_type(self, label: str) -> None:
        """Register a new type (after human approval)."""
    
    def is_known(self, label: str) -> bool:
        """Case-insensitive check."""
    
    def suggest_similar(self, label: str, n=3) -> list[str]:
        """Fuzzy match against known types. Returns top-N by SequenceMatcher ratio > 0.6."""
```

**No scraping yet.** The tracker starts empty and gets populated from two sources:
1. **Queue data**: on first load, scan all pending proposals' relation_changes for labels → seed the tracker (these are already-approved types).
2. **Full scrape**: later phase, populate from live Kanka data.

**Edit `queue_manager.py` — `load_queue()`**: After loading the JSON list, call `tracker.enrich_proposals(queue)` to annotate all pending relation changes before returning them. This is the backward-compat bridge.

---

## Phase 2 (Core): LLM Prompt Change + Parsing

This is the actual behavioral change. Do it early so you can validate whether the LLM produces useful output before investing in infrastructure.

### 2a. Edit `prompts.py` — Add relation section to SYSTEM_PROMPT

```
RELATION CHANGES:
If the session notes mention new or changed relationships for this entity, include a 
"relation_changes" array in your JSON output. Each entry has:
{
   "action": "create" | "update" | "delete",
   "target_name": "<entity name>",
   "relation": "<free-text relation label>",
   "attitude": "<optional descriptor>",
   "reason": "<brief explanation>"
}

KNOWN RELATION TYPES FOR THIS CAMPAIGN: {known_types_list}
- Prefer an existing type if one fits. If none fits, propose a new one — you'll be 
  able to explain why in the "reason" field.
- When proposing something new, briefly justify it (e.g., "Blood Oath is distinct from 
  Ally because it implies a magical binding, not just alignment").
```

### 2b. Edit `prompts.py` — Add `{known_types_list}` to USER_PROMPT_TEMPLATE

```python
USER_PROMPT_TEMPLATE = """...
KNOWN RELATION TYPES FOR THIS CAMPAIGN:
{known_types_list}

Update this entity's synopsis per the rules and JSON schema in the system prompt."""
```

### 2c. Edit `synopsis_generator.py` — Pass known types into prompts

In `build_synopsis_proposal()`:
- Accept optional `relation_tracker: RelationTypeTracker | None`.
- Build `{known_types_list}` from `tracker.get_sorted_labels(limit=15)` if present, else `'(not yet tracked)'`.
- Pass through `_build_prompts()` → user prompt.

### 2d. Edit `synopsis_generator.py` — Parse and validate relation_changes from LLM output

After parsing the LLM JSON response:
```python
raw_rels = result.get('relation_changes', [])
validated_rels = []
for rc in raw_rels:
    validated = dict(rc)
    if relation_tracker:
        label = rc.get('relation', '').strip()
        if relation_tracker.is_known(label):
            validated['_type_status'] = 'known'
            validated['similar_types'] = []
        else:
            validated['_type_status'] = 'new_suggested'
            validated['similar_types'] = relation_tracker.suggest_similar(label)
    else:
        validated['_type_status'] = 'unknown'  # no tracker available
    validated_rels.append(validated)

proposal['relation_changes'] = validated_rels
```

**Key design decision**: No `is_new_type` boolean from the LLM. The server derives `_type_status` purely from comparing against known types. This makes the system robust regardless of LLM reliability on boolean flags.

### 2e. Make relation_changes optional in JSON schema

The prompt's JSON schema should make `relation_changes` absent-by-default (not `"relation_changes": []`). An empty array is fine, but omitting it entirely prevents the LLM from generating spurious empty entries. The code defaults to `[]` if missing:
```python
raw_rels = result.get('relation_changes') or []
```

---

## Phase 3 (Later): Full Kanka Scrape + Incremental Updates

Once Phase 2 proves the LLM produces useful relation proposals, add real data.

**Edit `RelationTypeTracker.load_from_client()`**:
- Fetch all entities (characters, locations, organizations, creatures) via existing pagination.
- Collect every unique `relation` label from every entity's relations list.
- Store counts for ranking by popularity.

**Incremental strategy**: Persist `last_scraped_at` timestamp. On subsequent loads:
1. Load cached known_types + type_counts from disk (fast path — most sync runs won't need a full scrape).
2. For entities updated after `last_scraped_at`, fetch only those and merge new labels into the counts.
3. If no Kanka API filter for "updated since" is available, fall back to full scrape but cache aggressively.

**Edit `sync_engine.py` — on proposal approval**: After successfully applying a proposal with new relation types, call `tracker.merge_new_types(new_labels)` and persist. This way the tracker grows over time as humans approve LLM suggestions.

---

## Phase 4: Conflict Detection Enhancement

**Edit `relation_conflicts.py`** — Add `detect_unknown_types()`:

```python
def detect_unknown_types(proposals, relation_tracker):
    """Flag create/update actions using labels not in the known type set.
    
    Returns list of conflict dicts with keys:
      proposal_idx, entity_name, target_name, proposed_type, 
      similar_types (list[str]), conflict_kind="unknown_relation_type"
    """
```

Call this from `apply_resolutions()` when a tracker is available. This surfaces unknown types to the reviewer before sync so they can approve/reject/modify.

---

## Phase 5: Review Web UI — Minimal V1

**Goal**: Show that a relation type is new, let the human approve it. Skip fancy dropdowns for v1.

### 5a. Edit `review/web/__init__.py` — Add endpoints

```python
@app.route('/api/known-relation-types')
def get_known_types():
    """Return known types sorted by frequency."""
    tracker = _get_tracker()
    return jsonify({
        'types': tracker.get_sorted_labels(),
        'counts': dict(tracker.type_counts),
    })

@app.route('/api/known-relation-types', methods=['POST'])
def add_known_type():
    """Approve a new relation type."""
    data = request.get_json()
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'error': 'No label provided'}), 400
    tracker = _get_tracker()
    tracker.add_type(label)
    tracker.save()
    return jsonify({'ok': True, 'type': label})
```

### 5b. Edit `review/web/static/js/app.js` — Show badges + accept button

In the relation change card rendering (around line ~170), when `_type_status == "new_suggested"`:
- Add a yellow badge `[NEW TYPE]` next to the relation label.
- Show similar known types as suggestions: *"Did you mean: Ally, Rival?"*
- Add an **"Accept Type"** button that POSTs to `/api/known-relation-types`.

```javascript
// In renderContent(), inside relation card loop:
var typeBadge = '';
var suggestionHtml = '';
if (rc._type_status === 'new_suggested') {
    typeBadge = '<span class="badge-new-type">NEW TYPE</span>';
    if (rc.similar_types && rc.similar_types.length > 0) {
        suggestionHtml = '<div style="font-size:12px;color:var(--text-dim);margin-top:4px;">' +
            'Did you mean: <strong>' + rc.similar_types.join(', ') + '</strong>?</div>';
    }
}
html += '<span class="rel-action ' + actionClass + '">' + typeBadge + 
        escapeJsHtml(rc.action) + '</span>' +
        '<span class="rel-target">' + escapeJsHtml(p.entity_name) + ' --' + 
        escapeJsHtml(rc.relation) + '--> ' + escapeJsHtml(rc.target_name) + '</span>';
html += suggestionHtml;
if (rc._type_status === 'new_suggested') {
    html += '<button class="btn" onclick="acceptNewType(' + rcIdx + ')" style="padding:2px 8px;font-size:11px;margin-left:auto;">Accept Type</button>';
}
```

### 5c. On approval, auto-accept new types

In `approveAll()` / `approveSynopsisOnly()`: before syncing, collect all `_type_status === "new_suggested"` labels from the proposal's relation_changes and POST each to `/api/known-relation-types`. This way approved proposals automatically seed the tracker with genuinely useful new types.

---

## Phase 6: Tests

**New file:** `tests/test_sync/test_relation_types.py`
- `test_load_save_roundtrip()` — persist + reload preserves counts
- `test_is_known_case_insensitive()` — "ALLY".is_known() == True
- `test_suggest_similar_exact_match_returns_empty()` — exact known type → no suggestions
- `test_suggest_similar_fuzzy()` — "Allie" → ["Ally"]
- `test_enrich_proposals_adds_fields()` — loaded proposal gets `_type_status` + `similar_types`
- `test_enrich_proposals_backward_compat()` — proposals without prior enrichment get populated

**New file:** `tests/test_sync/test_relation_parsing.py` (mock-LLM regression)
- `test_parse_valid_relation_changes()` — mock LLM returns relation_changes → validated correctly
- `test_parse_no_relation_changes()` — missing key → defaults to []
- `test_validate_known_type_not_flagged()` — known label gets `_type_status: "known"`
- `test_validate_new_type_flagged_with_similar()` — unknown label gets `_type_status: "new_suggested"` + similar_types

**Edit `tests/test_sync/test_relation_conflicts.py`:**
- Add `test_detect_unknown_types_flagged()` 
- Add `test_apply_resolutions_with_tracker_includes_unknown_type_check()`

---

## File Change Summary

| File | Action | Description |
|------|--------|-------------|
| `kanka_wiki_updater/sync/relation_types.py` | **NEW** | `RelationTypeTracker` — store, lookup, suggest, persist |
| `kanka_wiki_updater/core/prompts.py` | **EDIT** | Add relation section + `{known_types_list}` to prompts; update JSON schema |
| `kanka_wiki_updater/sync/synopsis_generator.py` | **EDIT** | Pass tracker into prompts, parse+validate `relation_changes` from LLM output |
| `kanka_wiki_updater/review/queue_manager.py` | **EDIT** | Enrich loaded proposals with `_type_status` + `similar_types` on load (backward compat) |
| `kanka_wiki_updater/sync/relation_conflicts.py` | **EDIT** | Add `detect_unknown_types()` function |
| `kanka_wiki_updater/sync/sync_engine.py` | **EDIT** | Integrate tracker, persist new types on approval |
| `kanka_wiki_updater/review/web/__init__.py` | **EDIT** | Add `/api/known-relation-types` GET + POST endpoints |
| `kanka_wiki_updater/review/web/static/js/app.js` | **EDIT** | Show `[NEW TYPE]` badges, similar-type suggestions, accept button |
| `tests/test_sync/test_relation_types.py` | **NEW** | Tests for RelationTypeTracker |
| `tests/test_sync/test_relation_parsing.py` | **NEW** | Mock-LLM regression tests for parsing + validation |
| `tests/test_sync/test_relation_conflicts.py` | **EDIT** | Add unknown type detection tests |

---

## Execution Order (Revised)

1. **Phase 1** — Thin tracker + queue enrichment (foundation, backward compatible)
2. **Phase 2** — LLM prompt change + parsing (**core behavioral change; validate this works first**)
3. **Phase 6** — Tests for tracker + mock-LLM parsing tests
4. **Phase 5** — Review UI badges + accept button (minimal v1, no dropdown)
5. **Phase 4** — Conflict detection enhancement
6. **Phase 3** — Full Kanka scrape + incremental updates (optimization, after core works)

This order validates the LLM behavior early before investing in scraping infrastructure. If the prompt engineering doesn't produce useful relation proposals, you can pivot without having written the full scraper.
