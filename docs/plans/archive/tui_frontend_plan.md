# TUI Frontend — Implementation Plan

## Overview

Build a terminal UI (Textual-based) at `kanka_wiki_updater/review/tui/` with full parity to the existing Flask web frontend. It reads/writes `pending_changes.json` directly via the existing `queue_manager` module (no Flask/HTTP dependency).

**Package structure:**
```
review/tui/
├── __init__.py          # empty or re-exports
├── __main__.py          # python -m entry point
├── app.py               # Textual App subclass (main entry)
├── screens/
│   ├── review.py        # Main review screen (split-pane)
│   └── sync.py          # Sync progress screen
├── widgets/
│   ├── sidebar.py       # Proposal list sidebar (tabbed: New/Reviewed/Sync)
│   ├── detail.py        # Right detail panel (entity info, diff, relations)
│   ├── diff_view.py     # LCS-based unified/side-by-side diff renderer
│   ├── relation_editor.py  # Relation CRUD form
│   └── sync_progress.py # Live entity progress display
└── utils.py             # HTML→plaintext, journal link rendering, shared helpers
```

**New dependency:** Add `textual>=1.0.0` to `requirements.txt`.

---

## Screen Layout (Main Review Screen)

```
┌──────────────────────────────────────────────────┐
│  Kanka Wiki Review     [stats bar]               │  ← Header
├─────────────┬────────────────────────────────────┤
│ [New│Reviewed│Sync]  │  Entity Name (kind)       │
│             │          │  ← source journal        │
│ ┌─────────┐ │          │  change_summary          │
│ │UPD Alice │ │          │                          │
│ │  Session1│ │          │  [Regenerate btn]        │
│ │NEW Bob   │ │          │                          │
│ │  UPD Carol│ │         │  ═══ Synopsis ═══       │
│ │  Session2│ │          │  [diff view or editor]   │
│ │          │ │          │                          │
│ │          │ │          │  ═══ Relations ═══       │
│ │          │ │          │  [relation cards]        │
│ │          │ │          │  [add relation form]     │
├─────────────┴────────────────────────────────────┤
│ [Approve All] [Synopsis Only] [Reject]  ⌨ n/p a/r│  ← Action bar
└──────────────────────────────────────────────────┘
```

**Textual widgets used:**
- `Header` — app title + stats
- `TabbedContent` — New / Reviewed / Sync tabs in sidebar
- `ListView` — proposal list (sidebar)
- `ContentSwitcher` + custom `Static` — detail panel
- `TextArea` — inline synopsis editing
- `DataTable` or custom `Static` — relation cards
- `Input` + `Select` — add/edit relation forms
- `Worker` / `set_interval` — background sync, elapsed timer
- `Footer` — keyboard shortcut hints

---

## Phase 1: Project Setup & Core Infrastructure

### 1a. Add textual dependency

Edit `requirements.txt`, append `textual>=1.0.0`.

### 1b. Create module skeleton

Files:
- `review/tui/__init__.py` — empty
- `review/tui/__main__.py` — `from .app import TUIReplyApp; TUIReplyApp().run()`
- `review/tui/utils.py` — helpers

### 1c. Implement `utils.py`

Functions:
- `strip_html(text)` — strip HTML tags (for terminal display)
- `render_journal_links(text)` — format `[journal:N|Name]` for terminal (colored/inlined)
- `normalize_diff_lines(text)` — strip HTML, split lines, trim
- `compute_lcs_diff(old_lines, new_lines)` — LCS-based line diff returning `[{'type': 'keep'|'del'|'add', 'line': str}]`
- `entity_status_icon(status)` — map pending/processing/done/skipped/error to Unicode symbols
- `proposal_status_badge(proposal)` — coloured label for new/update/applied/rejected

### 1d. Create `app.py` — main App

- Subclass `textual.app.App`
- CSS: `tui.tcss` (inline or file) — define color variables matching the existing dark theme (amber accents on dark background)
- Compose: `Header`, main `ReviewScreen`, `Footer`
- Key bindings: `n`/`p`/`a`/`s`/`r`/`g`/`e`/`q`/`escape`
- `on_mount`: load proposals via `queue_manager.load_queue()`, populate state

---

## Phase 2: Sidebar Widget

### 2a. Implement `widgets/sidebar.py`

A `Vertical` container wrapping:
- `Tabs` or custom tab bar: "New" | "Reviewed" | "Sync"
- `ListView` for proposal items

When tab changes, filter the list:
- **New:** `status == 'pending'`; new entities sorted before updates
- **Reviewed:** `status in ('applied', 'rejected')`
- **Sync:** shows sync progress (delegated to SyncProgress widget)

Each proposal list item shows:
- Badge: `[NEW]` or `[UPD]` (colored)
- Entity name
- Source journal (dimmed)
- Status icon (✓ for applied, ✗ for rejected)

Message emitted on selection: `ProposalSelected(index: int)`

---

## Phase 3: Detail Panel

### 3a. Implement `widgets/detail.py`

A `VerticalScroll` container that renders based on the selected proposal:

**Header section:**
- Entity name + kind (or suggested_type for new_entity)
- Source journal (with hyperlink if `_source_journal_url`)
- `change_summary` for updates

**Warning section (conditional):**
- Dropped mention links → critical warning
- Truncation warning → show "Regenerate" button
- Info-loss warning (<65% length) → critical warning

**Synopsis / Draft section:**
- For `update` proposals: diff view (unified or side-by-side) showing previous vs proposed
- For `new_entity` proposals: draft_entry text
- Toggle button: "Unified" ↔ "Side-by-side"
- Click-to-edit: switches to `TextArea` with Save/Cancel buttons
- Keyboard: `e` to start editing, `Escape` to cancel, `Ctrl+S` or button to save

**Status badge:** shown if proposal is applied/rejected

Messages emitted:
- `EditStarted(field)`
- `EditSaved(text)`
- `EditCancelled()`

### 3b. Implement `widgets/diff_view.py`

- `UnifiedDiff(old_text, new_text)` — render LCS diff with `+`/`-`/` ` prefixes, using Rich markup or Textual `RichLog`
- `SideBySideDiff(old_text, new_text)` — two-column `Horizontal` layout
- Color scheme: green for additions, red for deletions, dim for unchanged

---

## Phase 4: Relation Editor

### 4a. Implement `widgets/relation_editor.py`

Renders within the detail panel when the selected proposal has `relation_changes`:

**Existing relation cards** (one per relation change):
- Action badge (create/update/delete — colored)
- `owner_name` --[relation]--> `target_name`
- Attitude line
- Reason line
- "NEW" badge for `_type_status == 'new_suggested'`
- Delete button per card
- Inline editable fields (type, target) with `Input` widgets
- Save button appears on change

**Add new relation form:**
- Target name `Input` (with autocomplete suggestions from all entity names)
- Action `Select` (create/update)
- Relation type `Input` (with autocomplete from known relation types)
- Attitude `Input`
- "Add" button

On save: calls `queue_manager.add_relation_change()` / `update_relation_change()` / `delete_relation_change()` then `save_queue()` and refreshes.

---

## Phase 5: Actions & State Management

### 5a. Action bar (at bottom of review screen)

Buttons:
- "Approve All" (key: `a`) — calls `queue_manager.update_status(..., 'approved_all')` then `sync_engine.apply_proposal()` then `save_queue()`
- "Synopsis Only" (key: `s`) — same but with `'approved_synopsis_only'`
- "Reject" (key: `r`) — `update_status(..., 'rejected')`
- "Regenerate" (key: `g`) — calls `synopsis_generator.regenerate_proposal()` (for truncated proposals)

### 5b. Inline editing workflow

1. `e` key or click on synopsis → switch to `TextArea`
2. Edits are local until "Save" (or `Ctrl+S`) → calls `queue_manager.edit_proposal_text()` + `save_queue()`
3. `Escape` cancels (with confirmation if dirty)

### 5c. Proposal advancement

After approve/reject, auto-advance to the next visible proposal (forward first, then backward).

---

## Phase 6: Sync Screen (Background Pipeline)

### 6a. Implement `widgets/sync_progress.py`

When the user switches to the Sync tab, they see:

**Header row:**
- Status badge: `IDLE` | `RUNNING` | `COMPLETED` | `ERROR`
- Elapsed time timer
- Entity summary (e.g. "15 entities, 12 done")
- "Run Sync" / "Cancel Sync" button

**Journal groups with entity cards:**
```
╔═ Session 42 (3 entities, 2/3 done) ═══════════════╗
║  ✓ Alice        ✓ Bob        ✗ Carol (error)      ║
╚════════════════════════════════════════════════════╝
```

### 6b. Background sync via `Worker`

On "Run Sync":
1. Clear previous sync state
2. Create callbacks dict (matching the `sync_events.py` contract)
3. Call `sync_orchestrator.start_sync(callbacks=callbacks, cancelled_event=event)`
4. Start a `Worker` that polls `get_job_status(job_id)` or receives callbacks
5. Show real-time updates in sync_progress widget
6. On completion, show summary banner with "Review New Proposals" button

### 6c. Cancellation

The "Cancel Sync" button calls `sync_orchestrator.cancel_sync(job_id)` and sets the cancellation `Event`.

---

## Phase 7: Entity Autocomplete & Relation Types

### 7a. Entity autocomplete

On app startup (or first time a relation editor is opened), load all Kanka entities via `KankaClient` (same logic as Flask route `/api/entities`). Cache names for `Input` suggestions.

### 7b. Known relation types

Load from `queue_manager.get_tracker().get_sorted_labels()`. Cache and use for `Input` suggestions in relation editor.

When a new relation type is typed in the relation editor, call `queue_manager.add_known_relation_type(label)` to persist it.

---

## Phase 8: Integration & Polish

### 8a. Keyboard shortcuts panel

Toggleable overlay showing all shortcuts (same as web frontend's `⌨ Shortcuts ▾`).

### 8b. Toast notifications

Show brief success/error/warning messages at the bottom of the screen, auto-dismiss after a few seconds.

### 8c. Loading overlay

Show a modal with spinner + status text during long operations (sync runs, regeneration).

### 8d. Edit `__main__.py` entry points

Add `review-tui` script in `pyproject.toml`:
```toml
[project.scripts]
kanka-wiki-updater = "kanka_wiki_updater.cli.__main__:main"
review-tui = "kanka_wiki_updater.review.tui.__main__:main"
```

---

## File-by-File Implementation Order

| # | File | Depends On | Description |
|---|------|-----------|-------------|
| 1 | `requirements.txt` | — | Add `textual>=1.0.0` |
| 2 | `review/tui/__init__.py` | — | Empty |
| 3 | `review/tui/utils.py` | — | HTML stripping, diff, formatting helpers |
| 4 | `review/tui/app.py` | 2,3 | Main `App` class, CSS, keybindings |
| 5 | `review/tui/screens/review.py` | 4 | Main split-pane screen, state management |
| 6 | `review/tui/widgets/sidebar.py` | 5 | Proposal list + tabs |
| 7 | `review/tui/widgets/diff_view.py` | 3 | LCS diff renderers |
| 8 | `review/tui/widgets/detail.py` | 5,7 | Detail panel with edit/diff |
| 9 | `review/tui/widgets/relation_editor.py` | 8,5 | Relation CRUD |
| 10 | `review/tui/widgets/sync_progress.py` | 5 | Live sync progress |
| 11 | `review/tui/screens/sync.py` | 10 | Sync screen (or integrated into review) |
| 12 | `review/tui/__main__.py` | 4 | `python -m` entry point |
| 13 | `pyproject.toml` | 12 | Script entry point |

---

## Data Flow Summary

```
┌──────────────┐     queue_manager          ┌──────────────────┐
│  pending_    │◄──── load_queue / ─────────►│  TUI Frontend    │
│  changes.json│      save_queue             │  (Textual App)   │
└──────────────┘                             │                  │
       ▲                                    │  Sidebar ◄──► Detail  │
       │     sync_orchestrator              │  Panel            │
       │   ┌────────────────┐                │       │            │
       │   │ start_sync()   │── callbacks──►│  Sync Progress    │
       │   │ cancel_sync()  │                │       │            │
       │   │ get_job_status()│               │       ▼            │
       │   └────────────────┘                │  sync_engine      │
       │                                    │  (apply proposal) │
       │     sync_engine                     │       │            │
       │   ┌────────────────┐                │       ▼            │
       └───│ apply_proposal()│◄─────────────│  KankaClient      │
           └────────────────┘                └──────────────────┘
```

All mutations flow through `queue_manager.save_queue()` which writes atomically to disk. The sync pipeline uses `sync_orchestrator.start_sync()` with callbacks for real-time progress, and individual proposal approval calls `sync_engine.apply_proposal()` directly (same as the web frontend).

---

## Key Design Decisions

1. **Direct JSON I/O, not HTTP.** The TUI imports `queue_manager`, `sync_orchestrator`, and `sync_engine` directly — no Flask dependency, no network stack for local operations. This is simpler, faster, and avoids port conflicts.

2. **Reuse existing business logic.** All data validation, entity resolution, relation CRUD, and sync logic lives in the existing modules. The TUI is purely a presentation layer on top of the same functions the web frontend uses.

3. **Rich markup for terminal readability.** Use `[bold]`, `[dim]`, `[color]` tags (Textual's Rich-inspired markup) for colored diffs, badges, and warnings. The CSS-driven theming keeps visuals consistent with the web UI.

4. **`Worker` for sync.** Textual's `Worker` runs the sync pipeline in a background thread without blocking the UI. Callbacks update the sync progress widget in real-time.

5. **Same keyboard shortcuts as the web version** (`n`/`p`/`a`/`s`/`r`/`g`/`e`/`escape`/`q`) for muscle-memory consistency.

---

## Testing Strategy

- Unit tests under `tests/test_review/test_tui/` for `utils.py` functions (strip_html, diff, formatting)
- Integration tests for widget composition using Textual's `pilot` API (`app.run_test()`)
- Smoke test: launch the app, navigate between tabs, select proposals, verify rendering
