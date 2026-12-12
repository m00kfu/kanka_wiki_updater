# Plan: Editable Entity Dropdowns for Relation Card Targets

## Overview

Replace plain-text `target_name` display in relation cards with editable `<input>` fields backed by HTML5 `<datalist>` autocomplete dropdowns covering all four entity types (characters, locations, organizations, creatures). Store both `target_entity_id` and `target_name` on save. Extend the existing `/api/proposals/<index>/relation` update route to forward these new fields through.

---

## 1. Backend: New `/api/entities` endpoint (`web/__init__.py`)

**Location:** After the `add_known_type` route (~line 230), before `/proposals/<int:index>/regenerate`.

**What it does:**
- Creates a single `KankaClient()` instance
- Calls all four fetch methods in parallel: `get_characters()`, `get_locations()`, `get_organizations()`, `get_creatures()`
- Merges results into a flat list of `{id, name}` dicts (using each entity type's local `id` field)
- Returns JSON: `{ "entities": [{ id: 123, name: "Aragorn" }, ...] }`

**Key detail:** Organizations endpoint in Kanka uses `"organisations"` (British spelling). The client already handles this via `get_organizations()` → `_get_all_pages('organisations')`. Just map the response consistently — all entries use `{id, name}` regardless of type.

**Error handling:** If any fetch fails, skip that type and continue with others. Return whatever was collected. This prevents a single slow endpoint from blocking the whole autocomplete.

---

## 2. Frontend: Entity datalist infrastructure (`app.js`)

### 2a. Create combined datalist in `initDatalist()` IIFE (~line 13)

After creating `relationTypeDatalist`, also create entity datalists:

```js
var types = ['characters', 'locations', 'organisations', 'creatures'];
types.forEach(function(t) {
    var dl = document.createElement('datalist');
    dl.id = t + 'EntityDatalist';
    document.body.appendChild(dl);
});
// Plus one combined datalist for all entities
var allDl = document.createElement('datalist');
allDl.id = 'allEntityDatalist';
document.body.appendChild(allDl);
```

### 2b. New `loadEntities()` async function (~after `loadKnownTypes()`)

- Fetches `GET /api/entities`
- On success, calls a new `populateEntityDatalists(entities)` that distributes entities into the datalists

```js
function populateEntityDatalists(entities) {
    var dl = document.getElementById('allEntityDatalist');
    if (!dl) return;
    dl.innerHTML = '';
    entities.forEach(function(e) {
        var opt = document.createElement('option');
        opt.value = e.name.replace(/"/g, '&quot;').replace(/</g, '&lt;');
        opt.setAttribute('data-entity-id', e.id);
        dl.appendChild(opt);
    });
}

async function loadEntities() {
    try {
        var result = await apiCall('/api/entities', 'GET');
        if (result && result.entities) {
            populateEntityDatalists(result.entities);
        }
    } catch(e) { /* silent fail — plain text input still works */ }
}
```

### 2c. Call `loadEntities()` from `initApp()` (~line 1340)

Add alongside the existing `await loadKnownTypes();` call:

```js
loadEntities(); // fire-and-forget, parallel with loadKnownTypes
```

---

## 3. Frontend: Replace target_name display with editable input (`renderContent()`)

**Current code (~line ~240):**

```html
'--> ' + escapeJsHtml(rc.target_name) +
```

**Replace with:**

```html
'--> <input type="text" class="rel-target-input" data-index="' + rcIdx + '" value="' + targetAttrEsc + '" list="allEntityDatalist">' +
```

Where `targetAttrEsc` is the HTML-escaped version of `rc.target_name`.

**Also add a Save button next to the existing rel-save-btn:** The existing `.rel-save-btn` only appears when the relation type changes. Reuse the same Save button — show it whenever either the relation type OR the target has changed.

---

## 4. Frontend: Wire up change detection for target input (`renderContent()` event binding)

**Current listener (~line ~218):** Only checks `rel-type-input` value changes.

**Extended logic:**

```js
input.addEventListener('input', function() {
    var origValue = input.defaultValue;
    var currentVal = input.value.trim();
    var isNewType = currentVal && !knownRelationTypes.includes(currentVal);
    var hasChanges = currentVal !== origValue || isNewType;

    // Also check target changes
    var card = input.closest('.relation-card');
    var targetInput = card.querySelector('.rel-target-input');
    if (targetInput) {
        var origTarget = targetInput.defaultValue;
        var curTarget = targetInput.value.trim();
        hasChanges = hasChanges || (curTarget !== origTarget);
    }

    saveBtn.style.display = hasChanges ? '' : 'none';
});
```

---

## 5. Frontend: Extend `saveRelationEdit()` to include target changes

**Current flow (~line ~763):** Reads relation type from input, sends `{action:'update', target_name: rc.target_name, ...}`.

**Extended:** Also read the target input value and its selected entity ID:

```js
var relTargetInput = document.querySelector('.rel-target-input[data-index="' + idx + '"]');
var newTargetName = relTargetInput ? relTargetInput.value.trim() : rc.target_name;

// Get entity ID from selected datalist option
var entityId = null;
if (relTargetInput && relTargetInput.value) {
    var options = document.getElementById('allEntityDatalist').options;
    for (var i = 0; i < options.length; i++) {
        if (options[i].value === relTargetInput.value.trim()) {
            entityId = options[i].getAttribute('data-entity-id');
            break;
        }
    }
}

// Send updated payload
apiCall('/api/proposals/' + selectedIndex + '/relation', 'POST', {
    action: 'update',
    target_name: newTargetName,
    target_entity_id: entityId,  // NEW
    relation: newRelation,
    attitude: rc.attitude || '',
    reason: rc.reason || ''
});
```

---

## 6. Backend: Extend update route to forward new fields (`web/__init__.py`)

**Current `update_relation_change` call (~line ~180):**

```python
queue_manager.update_relation_change(
    queue, index, target_name,
    relation=data.get('relation', ''),
    attitude=data.get('attitude', ''),
    reason=data.get('reason', ''),
)
```

**Extended:**

```python
update_fields = {
    'relation': data.get('relation', ''),
    'attitude': data.get('attitude', ''),
    'reason': data.get('reason', ''),
}
# Forward target changes if provided
new_target_name = data.get('target_name')
if new_target_name is not None:
    update_fields['target_name'] = new_target_name
new_entity_id = data.get('target_entity_id')
if new_entity_id is not None:
    update_fields['target_entity_id'] = new_entity_id

queue_manager.update_relation_change(queue, index, target_name, **update_fields)
```

**Note:** The `target_name` lookup key in `update_relation_change` still uses the original `target_name` to find the entry. If the user changes the name, we first look up by old name then update both fields — this works because `rc.update(fields)` applies all changes atomically.

---

## 7. Backend: Update `queue_manager.py` docstrings (no logic change needed)

The existing `update_relation_change(**fields)` already accepts arbitrary field names via `**fields`, so it will automatically handle `target_entity_id`. Just update the docstring to document that `target_name` and `target_entity_id` can be passed.

---

## 8. Add-relation form: Also add entity autocomplete

The "Add new relation" form has a plain text `<input id="newRelTarget">`. Extend it similarly:

```html
<input type="text" id="newRelTarget" list="allEntityDatalist" placeholder="Target name (select or type)">
```

And in `addRelation()`, also resolve and send `target_entity_id` the same way as `saveRelationEdit()` does.

---

## Files changed (3 total)

| File | Changes |
|------|---------|
| `kanka_wiki_updater/review/web/__init__.py` | Add `/api/entities` endpoint; extend `update_relation_change` call to forward `target_name` and `target_entity_id` |
| `kanka_wiki_updater/review/web/static/js/app.js` | Create entity datalists in init; add `loadEntities()` + `populateEntityDatalists()`; replace target_name span with `.rel-target-input`; extend event binding to detect target changes; extend `saveRelationEdit()` and `addRelation()` payloads |
| `kanka_wiki_updater/review/queue_manager.py` | Update docstrings for `update_relation_change` (document new accepted fields) |

---

## Backward compatibility considerations

1. **Existing proposals** without `target_entity_id` will continue to work — the field is optional and only set when a user selects from the dropdown in the new UI.
2. **The datalist selection** is best-effort: if an entity is renamed/deleted on Kanka side, the name still works as a lookup key for applying changes.
3. **`loadEntities()` failures** are silently swallowed — the input still works as free-text (same behavior as before).
4. **The `target_name` lookup key** in `update_relation_change` uses the original name to find the entry, then updates fields atomically via `rc.update()`. This handles the rename case correctly.

---

## Testing approach

1. Start the web UI → verify entity datalist populates with entities from all four types
2. Select a proposal with existing relation changes → verify target names are editable inputs with autocomplete
3. Change a target name via dropdown selection → Save button appears → click Save → verify change persists on re-render
4. Type a custom name not in any datalist → Save → verify it's stored as free text (no entity ID)
5. Add a new relation → select target from dropdown → verify both name and ID are sent
