#!/usr/bin/env python3
"""One-off backfill of ``previous_entry_full`` into legacy applied entries.

Entries applied before commit fbfc2a5 lack ``previous_entry_full`` (the
verbatim pre-sync Kanka text, citation tags included), so revert falls back
to the citation-stripped ``previous_entry`` and wipes the entity's
``[journal:N|...]`` citations from Kanka.

Recoverable case: for an entity with applied updates E1 -> E2 -> ... -> En
(chronological), the verbatim text immediately before En was applied is
exactly E(n-1).proposed_entry -- that text was live on Kanka between the two
applies. Each link is validated by

    normalize_text(JOURNAL_LINK_RE.sub('', E(n-1).proposed_entry))
        == normalize_text(En.previous_entry)

A mismatch (manual Kanka edit or ingest-order gap between the two applies)
means the chain cannot prove the text; those entries keep the stripped
fallback. First-applied entries per entity are never backfilled: their
pre-apply text predates any recorded proposal (this tool introduced all
citations, so the original text carried none and the stripped fallback is
verbatim-correct for them).

Also mirrors the backfilled value into the matching ``proposals`` rows
(status='applied', same entity + previous_entry) so queue and batch log stay
consistent.

Usage:
    python3 scripts/backfill_previous_entry_full.py           # dry run
    python3 scripts/backfill_previous_entry_full.py --apply   # write to DB
"""

import json
import os
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kanka_wiki_updater.core.config import DATA_DIR
from kanka_wiki_updater.core.mentions import normalize_text
from kanka_wiki_updater.sync.synopsis_generator import JOURNAL_LINK_RE

DB_PATH = os.path.join(DATA_DIR, 'kanka_wiki_updater.db')


def _chain_ok(prev_entry, nxt_entry):
    """True when strip(prev.proposed_entry) matches nxt's recorded previous_entry."""
    prev_proposed = prev_entry.get('proposed_entry') or ''
    nxt_previous = nxt_entry.get('previous_entry')
    if not prev_proposed or nxt_previous is None:
        return False
    stripped = JOURNAL_LINK_RE.sub('', prev_proposed)
    return normalize_text(stripped) == normalize_text(nxt_previous)


def backfill(apply_changes: bool):
    con = sqlite3.connect(DB_PATH)
    batches = con.execute(
        'SELECT rowid, run_id, entries, reverted FROM applied_batches ORDER BY created_at, run_id'
    ).fetchall()

    # Flatten batches (chronological) into one ordered entry list.
    flat = []  # (rowid, reverted, entry)
    for rowid, _run_id, entries_json, reverted in batches:
        for entry in json.loads(entries_json):
            flat.append((rowid, reverted, entry))

    stats = {
        'total_entries': len(flat),
        'updates': 0,
        'skipped_reverted': 0,
        'already_had_full': 0,
        'backfilled': 0,
        'broken_link': 0,
        'first_entry': 0,
        'mirror_updated': 0,
    }

    # Group unreverted update entries by entity; chronological by batch order.
    by_entity = defaultdict(list)
    for pos, (rowid, reverted, entry) in enumerate(flat):
        if entry.get('proposal_type') != 'update':
            continue
        stats['updates'] += 1
        if reverted:
            stats['skipped_reverted'] += 1
            continue
        key = entry.get('entity_id') or entry.get('entity_name')
        by_entity[key].append((pos, rowid, entry))

    filled = []  # entries we filled: (rowid, entry)
    dirty_rows = {}  # rowid -> fresh entries list (mutated before write)

    for _key, items in by_entity.items():
        items.sort(key=lambda it: it[0])
        stats['first_entry'] += 1  # items[0] is this entity's first applied entry
        for i in range(1, len(items)):
            _pos, rowid, cur = items[i]
            prev = items[i - 1][2]
            if cur.get('previous_entry_full'):
                stats['already_had_full'] += 1
                continue
            if not _chain_ok(prev, cur):
                stats['broken_link'] += 1
                continue
            cur['previous_entry_full'] = prev.get('proposed_entry')
            stats['backfilled'] += 1
            filled.append((rowid, cur))
            if rowid not in dirty_rows:
                raw = con.execute('SELECT entries FROM applied_batches WHERE rowid=?', (rowid,)).fetchone()[0]
                dirty_rows[rowid] = json.loads(raw)

    # Replace filled entries inside their row's entries list.
    for rowid, entry in filled:
        rows_entries = dirty_rows[rowid]
        for j, e in enumerate(rows_entries):
            if (
                e.get('entity_name') == entry.get('entity_name')
                and e.get('previous_entry') == entry.get('previous_entry')
                and e.get('proposed_entry') == entry.get('proposed_entry')
            ):
                rows_entries[j] = entry
                break
        else:
            raise RuntimeError(f'filled entry not found in its batch row {rowid} (entity={entry.get("entity_name")})')

    # Mirror into proposals table (status='applied'), keyed by entity + previous_entry.
    verbatim_by_key = {
        (e.get('entity_name'), e.get('previous_entry')): e.get('previous_entry_full') for _rowid, e in filled
    }
    prop_rows = con.execute('SELECT id, payload FROM proposals').fetchall()
    prop_updates = []
    for pid, payload in prop_rows:
        p = json.loads(payload)
        if p.get('status') != 'applied' or p.get('previous_entry_full'):
            continue
        key = (p.get('entity_name'), p.get('previous_entry'))
        if key in verbatim_by_key:
            p['previous_entry_full'] = verbatim_by_key[key]
            prop_updates.append((pid, p))

    if apply_changes:
        for rowid, entries in dirty_rows.items():
            con.execute(
                'UPDATE applied_batches SET entries=? WHERE rowid=?',
                (json.dumps(entries), rowid),
            )
        for pid, p in prop_updates:
            con.execute('UPDATE proposals SET payload=? WHERE id=?', (json.dumps(p), pid))
        con.commit()
    stats['mirror_updated'] = len(prop_updates)
    con.close()

    mode = 'APPLIED' if apply_changes else 'DRY RUN'
    print(f'== {mode}: {DB_PATH} ==')
    for k, v in stats.items():
        print(f'  {k}: {v}')
    if filled:
        print('  sample backfills:')
        for _rowid, e in filled[:5]:
            print(f'    - {e.get("entity_name")}')
    if not apply_changes:
        print('\nNo changes written. Re-run with --apply to write.')


if __name__ == '__main__':
    backfill(apply_changes='--apply' in sys.argv)
