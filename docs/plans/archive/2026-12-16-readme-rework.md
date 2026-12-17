# README.md rework — reflect the project's current scope

## Context

The README was written when the tool was a narrow "sync journals → propose synopses → review in
browser" script. It has since grown: 3-tab web UI with ES-module frontend, journal-granularity revert
(CLI + web, live progress streaming, re-sync), token-bucket Kanka throttling, LLM provider
consolidation (`local`/`gemini`/`opencode`), batch-approve-per-journal, synopsis-only default,
pytest + bun test suites, `pip install -e .` entry point. The README is partially current but reads
as prose walls with stale details.

**User decisions (m000025):**
- Audience: **both** — friendly public-facing top, deeper internals section for the maintainer.
- Length: **full restructure, ~150–200 lines**.
- Config docs: **pointer only** — README documents just the two required vars inline and points at
  `.env.example` for everything else.
- **Add a Features list** near the top.
- **Leave out any mention of relation changes** — no relation editor, relation autocomplete,
  `known_relation_types`, default attitudes, relation-conflict detection, or `GENERATE_RELATIONS`
  in the README. The tool is presented as synopsis + entity maintenance. (Relation machinery exists
  in code but stays undocumented per user instruction.)

## Gaps found (README vs. current code)

### Stale / wrong
- Rate-limit note: "throttles to ~1 request every 2.1 seconds" → now a shared **token bucket** with
  burst capacity (`KANKA_REQUEST_INTERVAL` refill default 2.1s, `KANKA_BURST_TOKENS` capacity
  default 10, `0` disables proactive pacing). Mention conceptually only (config = pointer).
- Setup step 3 centers on LM Studio; provider model is now "any local OpenAI-compatible server"
  (`local`, default), with `gemini`/`opencode` alternatives.
- Revert section missing: live per-entry progress streaming, revert from web UI Sync tab,
  cross-journal conflict warnings, revert-with-re-sync (unmarks journal processed).
- Sync section missing: startup-phase hints, per-entity progress cards, per-journal retry.
- Missing feature: batch-approve all proposals for one journal (journal group header button).

### Missing entirely
- Features list.
- Pointer to `ARCHITECTURE.md` / `AGENTS.md` for deep detail (README currently duplicates some).
- Project-structure at-a-glance (short tree in internals section).
- (Optional, small) Development note: `pytest`, `bun test`, `ruff check` — user didn't explicitly
  select this; kept minimal, easy to drop.

### Structural issues
- 136 lines of mostly prose; "How it works" mixes pipeline internals with user instructions.
- "Notes & things worth tuning" is a grab-bag (relation items dropped per decision above).

## Approach

New structure (~150–200 lines):

1. **Title + pitch** — 2–3 sentences; "nothing auto-publishes" principle stated up front.
2. **Features** — bullet list: synopsis proposals per mentioned entity, new-entity suggestions,
   3-tab review UI with diffs + inline editing, regenerate, journal-tree grouping, batch approve
   per journal, sync from browser with live SSE progress + cancel + retry, journal-granularity
   revert (CLI + web) with conflict warnings + re-sync, citation-preserving undo, token-bucket
   throttling, local/Gemini/OpenCode LLM providers.
3. **Quick start** — Kanka token + campaign ID, `.env` (two required vars), pip install, launch
   web UI at 127.0.0.1:5555. One command block.
4. **Using it** — run sync after each session; review flow (New tab → approve/reject/edit →
   applied immediately); Reviewed tab diffs; Sync tab; keyboard shortcuts table.
5. **Undo & safety** — revert scopes (last batch / one journal / nuclear reset), what revert
   restores (verbatim citations), conflict warnings, re-sync behavior, CLI examples.
6. **How it works (internals)** — pipeline steps: ingest → entity resolution → LLM → SQLite queue
   → review/apply → applied-log → revert. Short module map. Pointer to `ARCHITECTURE.md`.
7. **Configuration** — pointer to `.env.example` (sectioned, exhaustive); note provider choice
   (`local` default / `gemini` / `opencode`) in one paragraph without var tables.
8. **Development** (small) — pytest, bun test, ruff.

## Files to modify

- `README.md` — full rewrite per above.
- No code changes. `ARCHITECTURE.md`/`AGENTS.md` untouched (README links to them).

## Reuse

- `.env.example` — source of truth for config (pointer target).
- `ARCHITECTURE.md`, `AGENTS.md` — factual sources for internals section; link, don't duplicate.
- `pyproject.toml` — entry point `kanka-wiki-updater` (`kanka_wiki_updater.cli.__main__:main`).
- `docs/plans/archive/2026-12-12-batch-approve-journal.md` — confirms batch-approve shipped.

## Steps

- [x] Rewrite README.md per the structure above
- [x] Fact-check every claim: CLI flags vs `cli/__main__.py`, shortcuts vs `static/js/main.js`,
      tabs/features vs routes + JS modules, throttling vs `core/kanka_client.py`
- [x] Ensure zero mentions of relations/relation types/attitudes/GENERATE_RELATIONS
- [x] Render check (structure, links, code fences)

## Verification

- Grep new README for forbidden terms: `relation`, `attitude`, `GENERATE_RELATIONS`.
- Cross-check env vars mentioned against `.env.example`.
- Cross-check commands against actual entry points.