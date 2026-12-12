# Plan: journal revert should force a true re-sync

> **Status:** ✅ Shipped (verified in code + test suite, archived 2026-12-12)

## Context

The journal-granularity revert (2026-12-12-revert-from-ui.md, shipped) currently ends a revert by
moving the journal's **applied** proposals back to `pending` ("New" tab) for re-approval. The
proposals are then stale artifacts of the old LLM run: they carry the old `previous_entry`, old
relations, and were generated against a pre-revert understanding of the journal.

The user wants revert to instead make the journal **fully re-syncable**: its proposals are
deleted and the journal is un-marked as processed, so the next sync run regenerates genuinely
new proposals (confirmed decisions: delete *all* journal proposals; no auto re-sync — the user
triggers sync afterwards).

## Approach

`revert_journal()` becomes the single entry point that (1) reverts Kanka changes batch-by-batch
(unchanged), (2) deletes every queue proposal from that journal, and (3) removes the journal
from the `processed_journals` table. `reset_journal_proposals()` is replaced by
`purge_journal_proposals()`.

## Files to modify

- `kanka_wiki_updater/core/state.py` — new `unmark_journal_processed(journal_id=None, title=None)`
  (DELETE from `processed_journals`, id preferred, title fallback for legacy records).
- `kanka_wiki_updater/cli/revert.py` —
  - replace `reset_journal_proposals()` with `purge_journal_proposals(journal_key)` using the
    existing `_entry_journal()` matcher; removes applied/pending/rejected alike, returns count.
  - `revert_journal()` calls purge + unmark after reverting batches; result gains
    `proposals_removed` and `journal_unmarked`. Unmark runs even when individual entries failed
    (user can retry via re-sync).
  - CLI `_main_journal` confirmation/completion text updated; module docstring's "stays
    processed" limitation replaced with "next sync regenerates".
- `kanka_wiki_updater/review/web/__init__.py` — `/api/revert/journal` stops calling
  `reset_journal_proposals` (now inside `revert_journal`); response exposes
  `proposals_removed` / `journal_unmarked`.
- `kanka_wiki_updater/review/web/static/js/app.js` — revert confirm + completion copy updated
  ("N proposal(s) removed — run Sync to regenerate this journal").
- Tests: `tests/test_cli/test_revert.py` (purge tests replace reset tests; revert_journal
  asserts purge + unmark), `tests/test_review/test_review_web.py` (route response fields,
  proposals deleted not pending).

## Reuse

- `_entry_journal()` (cli/revert.py) — journal matching for queue purge, same key logic as
  `collect_journal_batches` (id first, title fallback).
- `state.update_queue`/`save_queue` (core/state.py) — queue rewrite for deletion.
- `state.get_processed_journal_ids` / `mark_journal_processed` — processed-journal table shape.
- Sync already filters on processed ids (`ingest_journal.py:290`), so un-marking is all that's
  needed for regeneration; no sync-side changes.

## Steps

- [ ] 1. `state.unmark_journal_processed()` (+ small unit test).
- [ ] 2. `purge_journal_proposals()` in revert.py; drop `reset_journal_proposals`.
- [ ] 3. Fold purge + unmark into `revert_journal()`; update result dict + CLI text/docstring.
- [ ] 4. Web route: expose `proposals_removed`/`journal_unmarked`.
- [ ] 5. app.js copy updates.
- [ ] 6. Update/extend tests; run full suite.
- [ ] 7. Manual: revert a journal in the UI → proposals gone, journal eligible for re-sync,
      next sync produces fresh proposals.

## Verification

- `pytest tests/ -q` full suite green.
- Manual: Sync tab → revert a journal → queue loses its proposals; DB `processed_journals`
  row gone; run sync → journal reprocessed with brand-new proposals.

## Edge cases

- Legacy title-only entries: purge matches by title; unmark falls back to title match.
- Reverting a journal whose batches failed partially: proposals still purged + unmarked, so a
  fresh sync is the recovery path.
- Journals with proposals but no applied batches (pending only): not in `collect_journal_batches`,
  so revert UI doesn't offer them — unchanged behavior.