# Plan: Collapsible Tree Sidebar Grouped by Journal Entry

## Overview

Transform the flat proposal list in the sidebar into a collapsible tree grouped by `source_journal`. Each journal entry becomes a group header; clicking it expands/collapses its child proposals. Expand/collapse state and selection persist to `pending_changes.json` alongside the proposals array.

**Per-tab defaults:** The 'new' tab starts with all groups **expanded** (proposals are actionable and users need to see them). The 'reviewed' and 'sync' tabs start with all groups **collapsed** (these are review/audit views where users drill into specific journals).

**Design decisions:**
- `_tree_state` lives inside `pending_changes.json` for simplicity. Every consumer of this file is updated to handle the new object format.
- Expand/collapse state is stored **per tab** (`_tree_state.per_tab.new`, `per_tab.reviewed`, `per_tab.sync`). Each contains its own `expanded` array. This ensures per-tab defaults apply correctly on every session and user toggles in one tab don't affect another.
- Grouping is flat: `source_journal` values are used as-is (no path-based nesting, even if a journal name contains `/`).
- **Selection strategy:** Instead of storing a raw array index (which shifts on insert/delete/reorder), we store a stable identifier string in the format `<journal_name>::<entity_name>`. On restore, the frontend scans the proposals array to find the matching entry.

---

## Files to modify

| File | Change |
|------|--------|
| `kanka_wiki_updater/core/state.py` | Handle wrapped `{ proposals, _tree_state }` format in `_load()` / `_save()` |
| `kanka_wiki_updater/review/queue_manager.py` | All CRUD functions operate on `data['proposals']`; `save_queue()` accepts both formats |
| `kanka_wiki_updater/review/web/__init__.py` | Add `/api/tree-state` GET+POST endpoints; adapt routes to wrapped format |
| `kanka_wiki_updater/review/web/static/js/app.js` | Major refactor: tree grouping in `renderSidebar()`, new `treeState` variable, expand/collapse logic |
| `kanka_wiki_updater/review/web/static/css/style.css` | Add `.journal-group`, `.journal-header`, `.group-toggle`, `.journal-children` styles |

---

## Step 1: Data layer — persist expand/collapse state in `pending_changes.json`

**Where:** Backend: `core/state.py` and `review/queue_manager.py`
**What:** Add a top-level `_tree_state` key to `pending_changes.json`.

### New file format

The existing file is a plain JSON array. We change it to an object with two keys:

```json
{
  "proposals": [ ...existing proposal entries... ],
  "_tree_state": {
    "per_tab": {
      "new": { "expanded": ["journal name 1", "journal name 2"], "selected_id": null },
      "reviewed": { "expanded": [], "selected_id": null },
      "sync": { "expanded": [], "selected_id": null }
    }
  }
}
```

- `_tree_state.per_tab.<tab>.expanded` — per-tab array of journal names whose groups are currently expanded (empty = all collapsed for that tab).
- `_tree_state.per_tab.<tab>.selected_id` — stable identifier string in the format `<journal_name>::<entity_name>` for the last-selected proposal **in this tab**. `null` means nothing selected.

### Migration logic in `_load()` (`state.py`)

On load, detect format with guard rails:
- If value is a plain array → old format; auto-wrap it.
- If value is an object with `proposals` key → new format; use as-is. Preserve any existing `_tree_state`.
- If the file is corrupted, empty, or has neither shape → fall back to default `{ proposals: [], _tree_state: { per_tab: {} } }` (do **not** crash).

```python
def _load(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f'[WARN] Failed to load {path}: {exc}. Starting fresh.')
        return { 'proposals': [], '_tree_state': { 'per_tab': {} } }
    
    # Backward compat: old format is a plain list
    if isinstance(data, list):
        print(f'[MIGRATE] pending_changes.json was an array — auto-wrapping.')
        data = { 'proposals': data }
    
    # Ensure _tree_state exists
    ts = data.get('_tree_state')
    if not isinstance(ts, dict):
        print(f'[MIGRATE] pending_changes.json missing/invalid _tree_state — adding defaults.')
        ts = { 'per_tab': {} }
        data['_tree_state'] = ts
    
    # Ensure per_tab keys exist for all three tabs (old files may have had flat expanded array)
    if 'per_tab' not in ts or not isinstance(ts.get('per_tab'), dict):
        print(f'[MIGRATE] _tree_state missing/invalid per_tab — migrating from old format.')
        # If there's a legacy top-level 'expanded' key, migrate it to the 'new' tab
        legacy_expanded = ts.pop('expanded', [])
        legacy_selected_id = ts.pop('selected_id', None)  # goes to 'new' tab
        ts['per_tab'] = {
            'new': { 'expanded': legacy_expanded, 'selected_id': legacy_selected_id },
            'reviewed': { 'expanded': [], 'selected_id': None },
            'sync': { 'expanded': [], 'selected_id': None }
        }
    else:
        # Ensure all three tab keys exist with both expanded and selected_id
        for tab in ('new', 'reviewed', 'sync'):
            if tab not in ts['per_tab'] or not isinstance(ts['per_tab'][tab], dict):
                print(f'[MIGRATE] _tree_state.per_tab.{tab} missing — adding default.')
                ts['per_tab'][tab] = { 'expanded': [], 'selected_id': None }
            else:
                # Ensure selected_id key exists in each tab
                if 'selected_id' not in ts['per_tab'][tab]:
                    print(f'[MIGRATE] _tree_state.per_tab.{tab} missing selected_id — adding default.')
                    ts['per_tab'][tab]['selected_id'] = None
    
    return data
```

### `save_queue()` changes (`state.py` / `queue_manager.py`)

Accept both the wrapped object and a plain array for backward compat. **Critical:** if any caller passes a plain list, we must preserve `_tree_state` — otherwise the next load will see an unwrapped file and re-migrate.

```python
def save_queue(data):
    # If called with old-style plain list, wrap it
    if isinstance(data, list):
        current = load_queue()  # get existing wrapper
        data = { 'proposals': data, '_tree_state': current.get('_tree_state', {}) }
    _save(QUEUE_FILE, data)
```

### `load_queue()` return value

Returns the full wrapped object: `{ proposals: [...], _tree_state: { per_tab: { new: { expanded: [...], selected_id: ... }, reviewed: {...}, sync: {...} } } }`.

---

## Step 2: Backend — adapt queue_manager CRUD functions to work with wrapped format

**Where:** `review/queue_manager.py`
**What:** Every function that takes a `queue` parameter now operates on `queue['proposals']` internally.

### Changes needed in each function:

- **`edit_proposal_text(queue, index, text, proposal_type)`** → use `queue['proposals'][index]` instead of `queue[index]`
- **`update_status(queue, index, status_value)`** → use `queue['proposals'][index]`
- **`add_relation_change(queue, ...)`** → use `queue['proposals'][index]['relation_changes']`
- **`delete_relation_change(queue, index, target_name)`** → use `queue['proposals'][index]`
- **`update_relation_change(queue, index, target_name, ...)`** → use `queue['proposals'][index]`
- **`load_queue()`** → already returns wrapped object (Step 1)

### `save_queue()` in queue_manager.py

```python
def save_queue(data):
    """Persist *data* to *pending_changes.json*.

    Accepts either the new wrapped format { proposals: [...], _tree_state: {...} }
    or a plain list for backward compatibility.
    """
    if isinstance(data, list):
        current = load_queue()
        data = { 'proposals': data, '_tree_state': current.get('_tree_state', {}) }
    state._save(_queue_path(), data)
```

---

## Step 3: Backend — Flask API changes

**Where:** `review/web/__init__.py`
**What:** Adapt existing routes to use the wrapped format; add new `/api/tree-state` endpoints.

### Existing route adaptations

Every route that currently does `queue = queue_manager.load_queue()` and then accesses `queue[index]` must change to:

```python
data = queue_manager.load_queue()
queue = data['proposals']  # flat list for existing logic
tree_state = data.get('_tree_state', {})
```

All mutation routes (`update_status`, `edit_proposal`, `update_relation`, `regenerate_proposal`) must call:

```python
queue_manager.save_queue(data)  # pass the full wrapped object, not just proposals
```

### Why separate `/api/tree-state` endpoints?

The `_tree_state` lives inside `pending_changes.json`, which is already loaded by the proposals endpoint. However, we add dedicated GET/POST endpoints for tree state to **avoid a full save on every toggle** — toggling expand/collapse should be lightweight (just update the state file) rather than triggering the full proposal-save path.

### New endpoint: GET `/api/tree-state`

Returns the full `_tree_state` object including per-tab expand arrays and selected IDs.

```python
@app.route('/api/tree-state')
def get_tree_state():
    data = queue_manager.load_queue()
    ts = data.get('_tree_state', {})
    return jsonify({ 'per_tab': ts.get('per_tab', {}) })
```

### New endpoint: POST `/api/tree-state`

Accepts partial updates — only the fields present in the request body are merged. The frontend sends `{ per_tab: { <currentTab>: { expanded: [...], selected_id: ... } } }`.

```python
@app.route('/api/tree-state', methods=['POST'])
def update_tree_state():
    data = queue_manager.load_queue()
    if '_tree_state' not in data:
        data['_tree_state'] = { 'per_tab': {} }
    body = request.get_json() or {}
    # Merge per-tab state (only the tab key present)
    if 'per_tab' in body and isinstance(body['per_tab'], dict):
        ts = data['_tree_state'].setdefault('per_tab', {})
        for tab, val in body['per_tab'].items():
            if tab in ('new', 'reviewed', 'sync'):
                if not isinstance(ts.get(tab), dict):
                    ts[tab] = {}
                if 'expanded' in val:
                    ts[tab]['expanded'] = val['expanded']
                if 'selected_id' in val:
                    ts[tab]['selected_id'] = val['selected_id']
    queue_manager.save_queue(data)
    return jsonify({ 'ok': True })
```

---

## Step 4: Frontend — Restructure proposal loading/saving

**Where:** `app.js`
**What:** Adapt every place that reads/writes proposals to work with the new format.

### New global variable

```js
let treeState = { per_tab: {} }; // per-tab expand + last selection (stable ID)
// Helper to get current tab's expanded array
function getCurrentExpanded() {
  var pt = treeState.per_tab[currentTab];
  return pt && Array.isArray(pt.expanded) ? pt.expanded : [];
}
// Helper to get current tab's selected_id
function getCurrentSelectedId() {
  var pt = treeState.per_tab[currentTab];
  return pt ? pt.selected_id : null;
}
```

### Per-tab default expand state

On initial load (when the current tab has no `expanded` array), apply tab-specific defaults:
- **'new' tab** → auto-expand all groups (users need to see actionable proposals immediately).
- **'reviewed' / 'sync' tabs** → keep all collapsed (audit views; users drill into specific journals).

```js
function applyDefaultExpandState() {
  var expanded = getCurrentExpanded();
  if (expanded.length > 0) return; // user has explicit state — respect it
  if (currentTab === 'new') {
    // Expand all groups that have proposals in this tab
    var visibleIndices = getVisibleIndices();
    for (var i = 0; i < visibleIndices.length; i++) {
      var jName = proposals[visibleIndices[i]].source_journal || 'Uncategorized';
      if (expanded.indexOf(jName) === -1) {
        expanded.push(jName);
      }
    }
  }
  // reviewed and sync: stay collapsed — do nothing
}
```

### `loadProposals()` changes

After fetching `/api/proposals`, also fetch tree state:

```js
function loadProposals() {
  Promise.all([
    fetch('/api/proposals').then(r => r.json()),
    fetch('/api/tree-state').then(r => r.json()).catch(() => ({ per_tab: {} }))
  ]).then(function(results) {
    var proposalsData = results[0];
    treeState = results[1] || { per_tab: {} };

    // ... existing placeholder resolution logic using proposalsData ...

    // Restore selection by stable ID from current tab's state (not raw index)
    selectedIndex = null;
    var savedSelectedId = getCurrentSelectedId();
    if (savedSelectedId !== null) {
      for (var i = 0; i < proposals.length; i++) {
        var p = proposals[i];
        var jName = p.source_journal || 'Uncategorized';
        var id = jName + '::' + p.entity_name;
        if (id === savedSelectedId) {
          selectedIndex = i;
          break;
        }
      }
    }

    // Visibility check: if restored selection points to a proposal not visible in this tab, clear it
    if (selectedIndex !== null && getVisibleIndices().indexOf(selectedIndex) === -1) {
      selectedIndex = null;
      treeState.per_tab[currentTab].selected_id = null;
      saveTreeState();
    }

    applyDefaultExpandState();

    updateStats();
    renderSidebar();
    renderContent();
  });
}
```

### New helper: `saveTreeState()` (debounced)

Debounce saves to 500ms so rapid keyboard navigation doesn't flood the server with POSTs. Writes **only** the current tab's data into `treeState.per_tab[currentTab]`.

```js
var saveTreeTimeout = null;
function saveTreeState() {
  if (saveTreeTimeout) clearTimeout(saveTreeTimeout);
  saveTreeTimeout = setTimeout(function() {
    // Fire-and-forget — UI works fine even if this fails.
    apiCall('/api/tree-state', 'POST', {
      per_tab: { [currentTab]: { expanded: getCurrentExpanded(), selected_id: getCurrentSelectedId() } }
    }).catch(function() {});
  }, 500);
}
```

### Call `saveTreeState()` on every meaningful mutation

After any server-side change that could shift proposal indices or content, persist the current expand state:
- In `selectProposal()` — after setting selectedIndex and updating selected_id
- After approve/reject/edit/regenerate operations (already inside `.then()` callbacks)

---

## Step 5: Frontend — Rewrite `renderSidebar()` for tree grouping

**Where:** `app.js` → `renderSidebar()` (line ~117)
**What:** Replace flat list rendering with nested `<ul>/<li>` structure.

### Grouping helper function

```js
function getJournalGroups(visibleIndices) {
  var groups = {};
  var order = [];
  for (var i = 0; i < visibleIndices.length; i++) {
    var idx = visibleIndices[i];
    var p = proposals[idx];
    var key = p.source_journal || 'Uncategorized';
    if (!groups[key]) { groups[key] = []; order.push(key); }
    groups[key].push(idx);
  }
  return { groups: groups, order: order };
}
```

### New `toggleJournalGroup(journalName)` function

Toggles the journal name in the **current tab's** expanded array.

```js
function toggleJournalGroup(journalName) {
  var expanded = getCurrentExpanded();
  var idx = expanded.indexOf(journalName);
  if (idx === -1) {
    expanded.push(journalName);
  } else {
    expanded.splice(idx, 1);
  }
  saveTreeState();
  renderSidebar();
}
```

### New `renderSidebar()` structure

```js
function renderSidebar() {
  var sidebar = document.getElementById('sidebar');
  var html = '<div class="tab-bar" id="tabBar">' + /* ... unchanged tab buttons ... */ '</div>';
  html += '<div class="sidebar-list">';

  // Build visible indices (unchanged logic)
  var visibleIndices = getVisibleIndices();

  // Sort for 'new' tab (unchanged)
  if (currentTab === 'new') {
    var pending = [];
    for (var vi = 0; vi < visibleIndices.length; vi++) {
      pending.push(proposals[visibleIndices[vi]]);
    }
    pending.sort(function(a, b) {
      return (a.proposal_type === 'new_entity' ? 0 : 1) - (b.proposal_type === 'new_entity' ? 0 : 1);
    });
    // Rebuild visibleIndices from sorted proposals
    visibleIndices = [];
    for (var pi2 = 0; pi2 < pending.length; pi2++) {
      var origIdx = proposals.indexOf(pending[pi2]);
      visibleIndices.push(origIdx);
    }
  }

  // Group by journal (use current tab's expanded state)
  var grouped = getJournalGroups(visibleIndices);
  var currentExpanded = getCurrentExpanded();

  for (var gi = 0; gi < grouped.order.length; gi++) {
    var jName = grouped.order[gi];
    var childIndices = grouped.groups[jName];
    var isExpanded = currentExpanded.indexOf(jName) !== -1;
    var collapseClass = isExpanded ? '' : ' collapsed';

    html += '<div class="journal-group' + collapseClass + '">';
    html += '<div class="journal-header" onclick="toggleJournalGroup(\'' + escapeJs(jName) + '\')">';
    html += '<span class="group-toggle">' + (isExpanded ? '&#9660;' : '&#9654;') + '</span>';
    html += '<span class="group-name">' + escapeJsHtml(jName) + '</span>';
    html += '<span class="group-count">(' + childIndices.length + ')</span>';
    html += '</div>';

    // Child proposals — only rendered when expanded (CSS hides when collapsed)
    if (isExpanded) {
      html += '<ul class="journal-children">';
      for (var ci = 0; ci < childIndices.length; ci++) {
        var cIdx = childIndices[ci];
        var p = proposals[cIdx];
        var isActive = (cIdx === selectedIndex) ? ' active' : '';
        var kind = p.proposal_type === 'new_entity' ? 'NEW' : 'UPD';
        var badgeClass = p.proposal_type === 'new_entity' ? 'badge-new' : 'badge-upd';
        var statusBadge = '';
        if (p.status === 'applied') { statusBadge = '<span style="color:var(--green);font-weight:700;">&#10003;</span>'; }
        else if (p.status === 'rejected') { statusBadge = '<span style="color:var(--red);font-weight:700;">&#10007;</span>'; }

        html += '<li class="proposal-item' + isActive + '" onclick="selectProposal(' + cIdx + ')">' +
          '<div class="name"><span class="badge ' + badgeClass + '">' + kind + '</span>' +
          escapeJsHtml(p.entity_name) + statusBadge + '</div>' +
          '<div class="meta">' + (p.proposal_type === 'new_entity' ? p.suggested_type : p.entity_kind || '') + '</div></li>';
      }
      html += '</ul>';
    }

    html += '</div>'; // close journal-group
  }

  if (visibleIndices.length === 0) {
    html += '<div class="empty-state" style="padding:40px 16px;text-align:center;color:var(--text-dim);">No proposals in this tab.</div>';
  }

  html += '</div>'; // close sidebar-list
  sidebar.innerHTML = html;
}
```

---

## Step 6: Frontend — Update `selectProposal()` for tree awareness

**Where:** `app.js` → `selectProposal()` (line ~503)
**What:** Auto-expand the journal group when selecting a proposal inside it. Persist selection as a stable ID.

```js
async function selectProposal(i) {
  // Resolve sync-placeholder proposals (unchanged logic)
  if (proposals[i] && proposals[i]._sync_placeholder) {
    showLoading('Resolving proposal...', 'Fetching full data for: ' + proposals[i].entity_name);
    var result = await apiCall('/api/proposals', 'GET');
    hideLoading();
    if (!result) return;

    for (var j = 0; j < result.length; j++) {
      if (result[j].entity_name === proposals[i].entity_name && !result[j]._sync_placeholder) {
        proposals[i] = result[j];
        selectedIndex = i;
        renderSidebar();
        if (editingField) cancelEdit();
        renderContent();
        showToast('Proposal loaded', 'success');
        return;
      }
    }
    hideLoading();
  }

  // Set selection and auto-expand the containing journal group
  selectedIndex = i;
  var p = proposals[i];
  var jName = p.source_journal || 'Uncategorized';
  treeState.per_tab[currentTab].selected_id = jName + '::' + p.entity_name;  // stable identifier per tab
  var expanded = getCurrentExpanded();
  if (expanded.indexOf(jName) === -1) {
    expanded.push(jName);
  }
  saveTreeState();

  if (editingField) cancelEdit();
  renderSidebar();
  renderContent();
}
```

---

## Step 7: Frontend — Update `switchTab()` to use per-tab state

**Where:** `app.js` → `switchTab()` (line ~163)
**What:** Save the current tab's selection, switch to the target tab's expand/selection state. Each tab has its own independent expanded array and selected_id.

```js
function switchTab(tab) {
  if (tab === currentTab) return;
  if (editingField) cancelEdit();
  // Save current tab's selection before switching
  saveTreeState();
  currentTab = tab;
  selectedIndex = null;
  treeState.per_tab[currentTab].selected_id = null;  // clear for new tab
  renderSidebar();
  renderContent();
}
```

---

## Step 8: Frontend — Update mutation callbacks to persist tree state

**Where:** `app.js` → every `.then()` callback that modifies proposals (approveAll, approveSynopsisOnly, rejectCurrent, saveEdit, saveRelationEdit, addRelation, deleteRelation, regenerateProposal)

After each server-side mutation, after updating the local `proposals` array:

```js
// In each success callback, after proposals[selectedIndex] = result.proposal:
saveTreeState();  // persist current expand state alongside new proposal data
renderSidebar();
renderContent();
```

---

## Step 9: Frontend — Sync tab tree-style expand/collapse

**Where:** `app.js` → `_renderSyncContent()` / `renderSyncContent()` (lines ~351–470)
**What:** The sync tab already renders journal groups. Enhance with the same chevron toggle pattern, using `getCurrentExpanded()` for per-tab state.

In the existing journal group rendering loop, add expand/collapse to each `.journal-group-header`:

```js
// Inside renderSyncContent(), around line 405 where journal groups are rendered:
var isExpanded = getCurrentExpanded().indexOf(journalName) !== -1;
var collapseClass = isExpanded ? '' : ' collapsed';

html += '<div class="journal-group' + collapseClass + '">';
html += '<div class="journal-group-header" onclick="toggleJournalGroup(\'' + escapeJs(journalName) + '\')">';
html += '<span class="group-toggle">' + (isExpanded ? '&#9660;' : '&#9654;') + '</span>';
html += '&#128203; ' + escapeJsHtml(journalName);
html += '<span class="group-progress">(' + entities.length + ' entity' + (entities.length !== 1 ? 'ies' : '') + ', ' + doneCount + '/' + entities.length + ' done)</span>';
html += '</div>';

// Wrap entity cards in a container that hides when collapsed
if (isExpanded) {
  html += '<ul class="journal-children">';
  // ... existing entity card rendering ...
  html += '</ul>';
} else {
  // Still render entity cards but CSS will hide them; or skip rendering entirely for performance
  html += '<div class="entity-cards" style="display:none;">';
  // ... same entity card rendering ...
  html += '</div>';
}

html += '</div>'; // close journal-group
```

---

## Step 10: CSS — Add tree-specific styles

**Where:** `style.css` (append after existing `.proposal-item` rules, around line 120)

```css
/* ── Journal group tree structure ─────────────────────── */
.journal-group { border-bottom: 1px solid var(--border); }

/* Group header row — clickable toggle area */
.journal-header, .journal-group-header {
  display: flex; align-items: center; gap: 6px;
  padding: 8px 16px; cursor: pointer; user-select: none;
  font-size: var(--fs-xs); /* 12px */
  font-weight: 700; color: var(--text-dim);
  text-transform: uppercase; letter-spacing: 0.5px;
  transition: background 0.12s, color 0.12s;
}
.journal-header:hover, .journal-group-header:hover {
  background: var(--surface-hover); color: var(--text);
}

/* Expand/collapse chevron */
.group-toggle {
  display: inline-block; width: 14px; text-align: center;
  font-size: 10px; transition: transform 0.15s ease; flex-shrink: 0;
  line-height: 1;
}

/* Collapsed state — hide children */
.journal-group.collapsed .journal-children { display: none !important; }
.journal-group.collapsed .group-toggle { transform: rotate(-90deg); }

/* Child list container */
.journal-children {
  list-style: none; margin: 0; padding: 0;
}

/* Indent child proposals within a group */
.journal-children > .proposal-item,
.journal-children > li.proposal-item {
  padding-left: 32px !important;
}

/* Empty state for tabs with no proposals */
.sidebar-list .empty-state {
  padding: 40px 16px; text-align: center; color: var(--text-dim);
  font-size: var(--fs-sm); /* 14px */
}
```

---

## Revised data flow

```
Page loads (initApp)
  │
  ├─ GET /api/proposals → proposals[] array
  ├─ GET /api/tree-state → { per_tab: { new: { expanded, selected_id }, reviewed: {...}, sync: {...} } }
  ├─ Restore selection by scanning for matching per-tab selected_id
  ├─ Visibility check: if restored index not in current tab's visible indices, clear it
  └─ If current tab's expanded is empty → apply per-tab default (new=expanded, reviewed/sync=collapsed)
       │
       ▼
renderSidebar() — groups visible proposals by source_journal using getCurrentExpanded()
  │
  ├─ For each journal group:
  │    ├─ Check current tab's expanded array for collapsed/expanded state
  │    ├─ Render chevron (▼ expanded, ▶ collapsed)
  │    └─ If expanded: render child <li> items; if collapsed: skip rendering
       │
       ▼
User clicks journal header → toggleJournalGroup(journalName)
  │
  ├─ Toggle name in current tab's expanded array (getCurrentExpanded())
  ├─ POST /api/tree-state { per_tab: { <currentTab>: { expanded: [...], selected_id: ... } } }
  └─ renderSidebar() — re-render with new collapsed state
       │
       ▼
User clicks child proposal → selectProposal(index)
  │
  ├─ Build stable ID: journalName + '::' + entity_name
  ├─ Set treeState.per_tab[currentTab].selected_id = stableID
  ├─ Auto-expand containing journal group (add to current tab's expanded if missing)
  ├─ POST /api/tree-state { per_tab: { <currentTab>: { expanded: [...], selected_id: ... } } }
  └─ renderSidebar() + renderContent()
       │
       ▼
User approves/rejects/edits proposal → server mutation
  │
  ├─ Server updates proposals[] in pending_changes.json
  ├─ Client receives updated proposal data
  ├─ Debounced POST /api/tree-state { per_tab: { <currentTab>: { expanded: [...], selected_id: ... } } }
  └─ renderSidebar() + renderContent() with fresh data
```

---

## Testing checklist

1. **Initial load — 'new' tab:** Open a page with multiple proposals from different journals. All groups in the 'new' tab should be **expanded** by default.
2. **Initial load — 'reviewed' / 'sync' tabs:** Switch to 'reviewed' or 'sync'. Groups should start **collapsed** (per-tab defaults).
3. **Persistence across reload** — expand some groups, refresh the page. Expanded state should be restored for that tab.
4. **Per-tab independence** — expand groups in 'new' tab, switch to 'reviewed'. The 'reviewed' tab shows its own collapsed state (not affected by 'new' tab toggles). Switch back to 'new' — groups remain expanded.
5. **Auto-expand on select** — click a proposal inside a collapsed group. The group auto-expands and the proposal is highlighted.
6. **Selection survives reorders** — approve/reject/delete a proposal, then reload. The previously-selected proposal should still be selected even though indices shifted (stable ID restore).
7. **Per-tab selection independence** — select a proposal in 'new' tab, switch to 'reviewed', switch back to 'new'. The same proposal should still be selected.
8. **Selection visibility check** — select a proposal in 'new' tab, switch to 'reviewed', reload the page. Selection should clear since that proposal isn't visible in 'reviewed'.
9. **Sync tab grouping** — run a sync; as entities appear, they should be grouped under journal headers with chevron toggle.
10. **Empty tabs** — switch to a tab with no proposals (e.g., 'reviewed' on fresh data). Show "No proposals in this tab" message instead of empty sidebar.
11. **Uncategorized fallback** — if a proposal has no `source_journal`, it should appear under an "Uncategorized" group.
12. **Keyboard navigation** — n/p keys still navigate between visible proposals correctly regardless of collapsed state (collapsed items are not in the visible indices).
13. **Debounce saves** — rapidly press n/p 20 times. Only one POST fires ~500ms after the last keypress.
14. **Backward compat** — open a `pending_changes.json` that is still a plain array (old format). It should auto-wrap with legacy state migrated to the 'new' tab, and work normally.
15. **Corrupted file fallback** — create a `pending_changes.json` with invalid JSON. The app should log a warning, start fresh, and not crash.

---

## Risk mitigations

1. **Backward compatibility:** Old `pending_changes.json` (plain array) is auto-wrapped on first load via `_load()` detection logic. Legacy flat `expanded` and `selected_id` arrays are migrated into the 'new' tab's per-tab state. Every code path that writes to this file goes through `save_queue()`, which wraps plain arrays back into the object format.
2. **Race conditions:** Tree state save is fire-and-forget via `apiCall`; if it fails, the UI still works — expand/selection state just doesn't persist across reloads.
3. **Existing sync placeholder logic:** Placeholder proposals (`_sync_placeholder: true`) are filtered out of tree grouping until resolved; once resolved they appear in their correct journal group under the real `source_journal`.
4. **Keyboard nav unchanged:** Since `getVisibleIndices()` and `_advance()` still work on raw indices, all existing keyboard shortcuts (n, p) continue to function identically — only rendering changed.
5. **Performance:** Collapsed groups don't render their child `<li>` elements at all (skipped in the if-block), reducing DOM size for large proposal lists.
6. **Selection stability:** Using `selected_id` (`<journal>::<entity>`) instead of a raw index means selection survives insertions, deletions, and reorders — as long as the proposal's journal and entity name don't change.
7. **Corrupted file resilience:** `_load()` catches JSON parse errors and missing keys, falling back to an empty default state rather than crashing.
8. **Per-tab independence (expand + selection):** Each tab stores its own `expanded` array and `selected_id` under `_tree_state.per_tab.<tab>`. Toggling groups or selecting proposals in one tab never affects another tab's state. Per-tab defaults only apply when a tab has no saved state (first visit).
9. **Debounce prevents POST flooding:** `saveTreeState()` batches rapid calls into a single request 500ms after the last call, preventing keyboard navigation from hammering the server.
10. **Per-tab selected_id prevents cross-tab leaks:** Since each tab has its own `selected_id`, switching tabs doesn't cause stale selection references — the visibility check in `loadProposals()` handles edge cases where a restored ID points to a proposal not visible in the current tab.
