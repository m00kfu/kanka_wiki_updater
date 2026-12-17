# UI Audit Quick Wins — 2026-12-17

## Context

Six "quick win" items from the recommended fix order in `.docs/ui-audit-2026-12-17.md`
(items 1–6 of the *Suggested order* section). Every audit claim below was re-verified
against current source before writing this plan; line numbers confirmed as of
`adad0d4`. Goal: ship the cheap, low-risk fixes first, leaving the structural items
(7–16 in the audit) for later passes.

## Findings (verified) & approach

### 1. H1 — modifier-key guard in the shortcut handler

`static/js/main.js` keydown listener (~line 306) guards edit mode and form fields but
never checks modifier keys. Consequences: `Ctrl/Cmd+A` → `approveAll()` (writes to the
live Kanka wiki), `Ctrl/Cmd+R` → `rejectCurrent()`, `Ctrl/Cmd+S`/`G`/`E` likewise.

**Fix:** one line after the existing guard:

```js
if (e.ctrlKey || e.metaKey || e.altKey) return;
```

### 2. H6 — `'phase'` in `/api/sync/status`

`routes_sync.py::sync_status` builds job dicts without `phase`, but
`sync_orchestrator.list_jobs()` already returns it (`sync_orchestrator.py:399`,
shape `{'phase', 'detail'} | None`), and the frontend reads `job.phase` in three
places (`sync-stream.js:47, 272, 444`) — the poll-fallback phase restore is dead code
today.

**Fix:** add `'phase': j.get('phase'),` to the dict in `sync_status`. Additive —
existing `test_sync_status_*` tests assert specific keys only, so nothing breaks.
**Test:** extend `tests/test_review/test_review_web.py` sync-status tests to assert
`phase` is present (seed a job record with a phase marker, e.g. in
`test_sync_status_reports_error` or `test_sync_status_active_flag`).

### 3. H7 — version-stamp static assets — **no action (premise outdated, user confirmed)**

The audit claims "Flask sets no `Cache-Control` for static files by default."
**Empirically false for this stack** (Flask 3.1.3): since Flask 2.0 the default is
`SEND_FILE_MAX_AGE_DEFAULT = None`, and Werkzeug then sends
`Cache-Control: no-cache` + `ETag` + `Last-Modified` for every static asset.
Verified against the live app via `test_client`:

```
/static/css/style.css  → Cache-Control: no-cache, ETag: "...", Last-Modified: ...
/static/js/main.js     → same
/static/js/state.js    → same
```

`no-cache` forces the browser to revalidate (ETag → 304 or fresh 200) on every reuse,
so the stale-UI / mixed-module-graph risk the audit describes **cannot occur** with
the current server. Also note: a `?v=` stamp on `main.js`/`style.css` would not even
cover the 13 sibling ES modules (relative imports don't inherit the query string),
so stamping the entry points alone is cosmetic.

**Decision (user, 2026-12-17): skip — no code change.** The server config already
does the right thing; the audit finding is marked obsolete for this stack.

### 4. M10 + M23 (partial) — toast timer race + live region

`static/js/ui.js::showToast` (~lines 8–15) schedules an independent 7 s `setTimeout`
per call — an error toast at t=0 plus a success toast at t=6 s gets hidden at t=7 s.

**Fix (M10):** module-level `_toastTimer` handle; `clearTimeout(_toastTimer)` before
each `setTimeout`. Internal-only change — 48 call sites across the JS modules,
signature unchanged, no caller edits.

**Fix (M23 partial):** `templates/index.html` line 60 — add
`role="status" aria-live="polite"` to `<div class="toast" id="toast">` so
approve/reject/revert confirmations and errors are announced. (Full M23 a11y pass
stays out of scope.)

### 5. M24 + M20 — contrast tokens + sticky `.sync-header` background

**M24:** `style.css` tokens fail WCAG AA (computed ratios, verified):

| token | current | vs `--bg` #0c0d10 | vs `--surface` #131519 |
|---|---|---|---|
| `--text-dim: #7a7468` | | 4.19:1 ✗ | 3.94:1 ✗ |
| `--text-muted: #504c42` | | 2.27:1 ✗ | 2.14:1 ✗ |

The audit's suggested `--text-muted: #726d60` **also fails** (3.77:1 vs surface) —
the binding constraint is `--surface` (lighter than `--bg`). Chosen replacements
(warm-grey hue preserved, dim > muted hierarchy preserved, both clear 4.5:1 against
*both* backgrounds with margin):

- `--text-dim: #948e80` → 5.96:1 vs bg, 5.60:1 vs surface
- `--text-muted: #87816f` → 5.00:1 vs bg, 4.70:1 vs surface

Out of scope (noted): `.entity-card.status-skipped { opacity: 0.55 }` compounds dim
text but is a card-level effect, not a token fix.

**M20:** `.sync-header` (~style.css:657) uses `background: inherit`; the parent chain
(`.sync-progress-container` → `.content` → `.main`) sets no background, so it computes
to transparent and rows scroll visibly under the sticky header. Body background is
`var(--bg)`, so **fix:** `background: var(--bg);`.

### 6. LOW — pluralization bugs in the completion banner

`static/js/ui.js::showCompletionSummary`:
- `total + ' entity' + (total !== 1 ? 'ies' : '')` → "5 **entityies** processed".
  Fix: `(total === 1 ? total + ' entity' : total + ' entities') + ' processed'`.
- `errors + ' error' + (errors !== 1 ? '' : 's')` → inverted: "3 error" / "1 errors".
  Fix: `(errors === 1 ? '' : 's')`.

## Files to modify

| File | Changes |
|---|---|
| `kanka_wiki_updater/review/web/static/js/main.js` | H1 modifier guard |
| `kanka_wiki_updater/review/web/routes_sync.py` | H6 `phase` field |
| `tests/test_review/test_review_web.py` | H6 test assertion |
| `kanka_wiki_updater/review/web/static/js/ui.js` | M10 shared timer; pluralization |
| `kanka_wiki_updater/review/web/templates/index.html` | M23 `aria-live`/`role` on `#toast` |
| `kanka_wiki_updater/review/web/static/css/style.css` | M24 tokens; M20 header background |

## Reuse

No new utilities needed — all edits are localized. No signature changes anywhere
(`showToast` keeps its 2-arg contract; `sync_status` response only gains a key).

## Impact analysis (GitNexus, run pre-edit per AGENTS.md)

- `sync_status` — LOW risk, 0 upstream callers (route only; frontend `fetch`).
- `create_app` — LOW risk, 2 direct callers (`main`, `__main__`).
- `showToast` — index reports CRITICAL/36 impacted, but the JS index is **stale**
  (references pre-split `static/js/app.js`, which no longer exists). Real surface:
  48 call sites via grep; the M10 fix is internal-only (timer handle), no contract
  change. Recommend a GitNexus re-index separately (out of scope here).

## Steps

- [x] 1. H1: modifier-key guard in `main.js` keydown handler
- [x] 2. H6: `'phase': j.get('phase'),` in `routes_sync.py::sync_status`; extend sync-status test in `tests/test_review/test_review_web.py`
- [x] 3. ~~H7: skipped — no code change (premise outdated, see §3)~~
- [x] 4. M10: shared `_toastTimer` in `ui.js::showToast`; M23: `role="status" aria-live="polite"` on `#toast` in `index.html`
- [x] 5. M24: `--text-dim: #948e80`, `--text-muted: #87816f` in `style.css`; M20: `.sync-header` `background: var(--bg);`
- [x] 6. Pluralization fixes in `ui.js::showCompletionSummary`
- [x] 7. `ruff check .` + `ruff format .`; `pytest tests/test_review/`; `bun test` (sanity); GitNexus `detect_changes` before commit

## Verification

- `pytest tests/test_review/test_review_web.py -v` — sync-status tests pass incl. new `phase` assertion.
- `ruff check .` clean; `bun test` green (no JS test covers ui.js; sanity only).
- Manual (launch `python -m kanka_wiki_updater.review.web`):
  - `Ctrl+A` / `Cmd+A` in the page no longer approves a proposal; plain `a` still does.
  - Fire two toasts within 7 s (e.g. quick approve + error) — the second survives its own 7 s window.
  - DevTools: `#toast` has `role="status"` + `aria-live="polite"`.
  - Computed colors: `.proposal-item .meta`, `.diff-col-header` etc. meet 4.5:1 (check with a contrast tool or DevTools).
  - Long sync: rows no longer scroll through the sticky `.sync-header`.
  - Completion banner reads "N entities processed", "1 error" / "3 errors".
  - `curl -s localhost:5555/api/sync/status | jq '.jobs[0].phase'` during a sync returns the phase marker (or `null` when none set, never a missing key).