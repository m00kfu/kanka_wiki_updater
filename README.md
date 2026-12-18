# Kanka Wiki Updater

Reads new session-note journals from your [Kanka](https://kanka.io) campaign and asks an LLM to
draft updated synopses for every character, location, and organization mentioned in them.
Proposals are queued for human review in a web UI — **nothing is published to the wiki without
your approval**, and everything that is applied can be undone.

## Features

- **Synopsis proposals** for every entity mentioned in each new session journal, drafted from the
  journal text plus the entity's current Kanka entry.
- **New-entity suggestions** — proper nouns mentioned in a session note that don't match anything
  existing (characters, locations, organizations, creatures) are proposed for creation.
- **Three-tab web review UI** — New (pending proposals), Reviewed (history + diffs), Sync (run the
  pipeline from the browser).
- **Journal-tree grouping** in the New tab, with a one-click **batch approve** per journal.
- **Inline editing**, unified/side-by-side diff views, and a **regenerate** button that re-runs a
  proposal through the LLM with a doubled token budget.
- **Live sync streaming** — server-sent events with per-entity progress, startup-phase hints,
  cancel support, and per-journal retry.
- **Journal-granularity undo** — revert one journal's changes from the CLI or the web UI, with live
  progress, cross-journal conflict warnings, and automatic re-sync of the reverted journal.
- **Citation-preserving undo** — the verbatim pre-change text (including `[journal:N|...]`
  citation tags) is recorded, so reverting restores citations exactly.
- **Polite API usage** — a shared token bucket paces Kanka requests and lets bursts of calls fire
  back-to-back before settling to the normal interval.
- **Multiple LLM providers** — any local OpenAI-compatible server (LM Studio, llama.cpp, ...),
  Google Gemini, or OpenCode Zen.
- **Synopsis-only by default** — the tool focuses on synopsis and entity maintenance.

## Quick start

1. **Get a Kanka API token**: Kanka profile → API → Create New Token (tokens last ~364 days).
2. **Get your campaign ID**: it's in the campaign URL, `kanka.io/w/<campaign_id>/...`.
3. **Have an LLM ready**: the default provider is `local` — any OpenAI-compatible server works
   (in LM Studio: load a model, Developer tab → Start Server, default port `1234`). Gemini and
   OpenCode Zen are also supported (see Configuration below).
4. **Configure**:

   ```bash
   cp .env.example .env
   # fill in KANKA_TOKEN and KANKA_CAMPAIGN_ID — everything else is optional
   ```

5. **Install and run**:

   ```bash
   pip install -r requirements.txt
   python -m kanka_wiki_updater.review.web    # web UI at http://127.0.0.1:5555
   ```

   Or install as a package for the CLI entry point:

   ```bash
   pip install -e .
   kanka-wiki-updater revert    # and other commands
   ```

## Using it

Run the tool after each game session:

1. Open the web UI and go to the **Sync** tab → **Run sync**. It fetches journals updated since
   the last run (tracked in the database), so it's safe to run repeatedly. New journals are
   processed one at a time with live progress; you can cancel mid-run or retry a single journal.
2. Switch to the **New** tab to review. Proposals are grouped by journal in a sidebar tree;
   new-entity suggestions come first (approving one makes it available for later proposals in the
   same session). For each proposal you can edit the text inline, approve it, reject it, or
   regenerate it. **Approving applies the change to Kanka immediately.** Each journal group has a
   batch-approve button that applies all of that journal's proposals at once.
3. The **Reviewed** tab shows applied and rejected proposals with diff views (unified or
   side-by-side) so you can see exactly what changed.

Keyboard shortcuts (outside text fields): `n`/`p` navigate proposals, `e` edit, `a` approve,
`s` approve synopsis only, `g` regenerate, `r` reject, `esc` cancel, `q` close the tab. The
**⌨ Shortcuts** button in the header lists them all.

## Undo & safety

Every applied change is logged, and undo comes in three scopes:

```bash
python -m kanka_wiki_updater.cli revert                    # undo the most recent unreverted batch
python -m kanka_wiki_updater.cli revert --journal "2026-07-25 - Too Many Cooks"   # undo one journal's changes
python -m kanka_wiki_updater.cli reset -y                  # nuclear undo to the first recorded state
```

- **Journal revert** undoes *every* unreverted change from one journal (newest batch first),
  deletes that journal's queued proposals, and un-marks it as processed — so the next sync
  regenerates genuinely fresh proposals for it.
- **Conflict warnings**: if reverting one journal would roll an entity back over changes applied by
  a *newer* unreverted batch, the UI warns you first (the most recent journal never warns).
- **Live progress**: journal reverts stream per-entry progress as they run.
- **Citations survive**: applied entries record the verbatim pre-change Kanka text alongside the
  citation-stripped version, so undo restores `[journal:N|...]` citation tags intact.
- The web UI's Sync tab has an **Applied changes** panel that offers the same journal-granularity
  revert without touching the CLI.

Undo won't redo something already reverted — see the docstring at the top of
`kanka_wiki_updater/cli/revert.py` for the exact rules and limitations.

## How it works

```
journals
   │
   ▼
ingest ──▶ entity resolution ──▶ LLM synopsis drafting
   │
   ▼
proposals queue (SQLite)          ← nothing reaches Kanka from here
   │
   ▼
review web UI (approve / reject / edit)
   │
   ▼
apply to Kanka ──▶ applied-log ──▶ revert / reset
```

1. **Ingest** (`kanka_wiki_updater/sync/ingest_journal.py`) fetches journals newer than the sync
   cursor and identifies which entities each one mentions — via Kanka's `[entity:N]` link syntax,
   with a conservative fuzzy name-match fallback for plain prose mentions
   (`kanka_wiki_updater/core/mentions.py`).
2. **Draft** — for each mentioned entity, the LLM proposes an updated synopsis built from the
   journal text and the entity's current entry (`kanka_wiki_updater/sync/synopsis_generator.py`).
   Journals are processed in in-fiction date order so synopses build chronologically.
3. **Queue** — proposals are stored in the SQLite database at
   `{DATA_DIR}/kanka_wiki_updater.db` (default `~/.local/share/kanka_wiki_updater/`, configurable
   via `DATA_DIR`). Nothing touches Kanka yet.
4. **Review & apply** — the web UI (`kanka_wiki_updater/review/web/`) is the only way proposals
   reach Kanka: approvals are applied immediately via `kanka_wiki_updater/sync/sync_engine.py`;
   rejections are just logged.
5. **Undo** — `kanka_wiki_updater/cli/revert.py` and `kanka_wiki_updater/cli/reset_to_first.py`
   reverse applied changes in reverse order using the applied-log.

The frontend is bundler-less ES modules under `review/web/static/js/`; backend routes are split
into blueprint modules. For the full module map, data model, and design constraints see
[ARCHITECTURE.md](ARCHITECTURE.md) and [AGENTS.md](AGENTS.md).

## Configuration

Copy `.env.example` to `.env` and fill in the two required variables: `KANKA_TOKEN` and
`KANKA_CAMPAIGN_ID`. Everything else — journal type filters, batch limits, throttling knobs, LLM
tuning, data directory — is optional and documented with defaults in
[`.env.example`](.env.example), which is the authoritative reference.

**LLM providers**: the default is `local` — point `LLM_BASE_URL` at any OpenAI-compatible server
and leave `LLM_MODEL` empty to auto-detect the loaded model. Set `LLM_PROVIDER=gemini` (with
`GEMINI_API_KEY` + `GEMINI_MODEL`) for Google Gemini, or `LLM_PROVIDER=opencode` (with
`OPENCODE_API_KEY`) for OpenCode Zen. If you see JSON parsing failures, try a model with better
structured-output capability or lower the temperature. Every LLM call logs real token usage to
stderr (`[llm] provider=... prompt_tokens=... completion_tokens=... finish_reason=...`) — use it
to size the max-tokens setting; `finish_reason=length` means the cap is too low.

## Notes

- **Session notes location**: this assumes session notes are Kanka **Journal** entities (the normal
  place for them — Kanka even has a built-in "Session" journal type). If yours live elsewhere
  (Posts, Notes, ...), `get_journals` in `kanka_wiki_updater/core/kanka_client.py` is the place to
  adapt, and `SESSION_JOURNAL_TYPES` in `.env` filters which journal types are ingested.
- **Entity resolution** works best if you use Kanka's `@mention` linking when writing session
  notes — that gives exact, unambiguous matches. The fuzzy fallback is intentionally conservative;
  tune its threshold in `kanka_wiki_updater/core/mentions.py` if it over- or under-matches.
- **Rate limits**: Kanka allows ~30 requests/minute (~90/minute for subscribers). The client paces
  requests with a shared token bucket by default; adjust the interval/burst settings in `.env` if
  you're under either limit.
- **The review web UI is desktop-only**: it uses no `@media` queries by design. Responsive
  (mobile/tablet) layouts were evaluated and intentionally not implemented — see
  `docs/plans/2026-12-17-design-tokens-fonts-responsive.md` if you want to revisit this.

## Development

```bash
pytest                 # Python test suite (tests/ mirrors the package layout)
bun test               # frontend pure-logic tests (tests/js/)
ruff check .           # lint
ruff format .          # format
```