"""Local state backed by a single SQLite database.

All persistence now lives in ``{DATA_DIR}/kanka_wiki_updater.db`` with seven
tables: ``proposals``, ``tree_state``, ``meta``, ``applied_batches``,
``processed_journals``, ``known_relation_types``, and ``sync_entity_results``.
Public function names
and signatures are identical to the previous JSON-based implementation so that
``ingest_journal.py``, ``cli/revert.py``, and the CLI never need changes.
"""

import datetime as _dt
import json
import sqlite3
import time
import uuid

from kanka_wiki_updater.sync.sync_events import PROPOSAL_STATUS_PENDING

from . import db

# ---------------------------------------------------------------------------
# Default shapes
# ---------------------------------------------------------------------------


def _default_tree_state():
    """Build a fresh default tree-state dict.

    A factory (not a shared constant) so callers can mutate the result in
    place without corrupting a module-level default for other callers.
    """
    return {
        'per_tab': {
            'new': {'expanded': [], 'selected_id': None},
            'reviewed': {'expanded': [], 'selected_id': None},
            'sync': {'expanded': [], 'selected_id': None},
        },
    }


# ---------------------------------------------------------------------------
# last-sync helpers (meta table)
# ---------------------------------------------------------------------------


def get_last_sync():
    """Return the last-sync timestamp string, or None."""
    with db.connect() as conn:
        row = conn.execute('SELECT value FROM meta WHERE key = ?', ('lastSync',)).fetchone()
        return row['value'] if row else None


def set_last_sync(value):
    """Persist a last-sync timestamp."""
    with db.transaction() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)',
            ('lastSync', str(value)),
        )


# ---------------------------------------------------------------------------
# Queue helpers
# ---------------------------------------------------------------------------


def load_queue():
    """Return the full wrapped object::

    { 'proposals': [...], '_tree_state': {...} }

    Every proposal carries a stable ``proposal_id`` (random 32-char hex, used
    by the review web API to address proposals without positional indices).
    Rows written before the ID mechanism existed get one backfilled here and
    persisted immediately, so the generated IDs survive across later loads.
    """
    with db.connect() as conn:
        rows = conn.execute('SELECT payload FROM proposals ORDER BY id').fetchall()
        proposals = [json.loads(r['payload']) for r in rows]

        row = conn.execute('SELECT state FROM tree_state WHERE id = 1').fetchone()
        ts = json.loads(row['state']) if row and row['state'] else _default_tree_state()

    added = False
    for p in proposals:
        if not p.get('proposal_id'):
            p['proposal_id'] = uuid.uuid4().hex
            added = True

    if added:
        # Migrate-once: persist the backfilled IDs right away so subsequent
        # loads return the same IDs.  One extra write after an upgrade, never
        # again (fresh writes always carry IDs).
        save_queue({'proposals': proposals, '_tree_state': ts})

    return {'proposals': proposals, '_tree_state': ts}


def _save_proposals(conn, proposals):
    """Delete all existing proposal rows and re-insert *proposals*."""
    conn.execute('DELETE FROM proposals')
    for p in proposals:
        conn.execute(
            'INSERT INTO proposals (payload) VALUES (?)',
            (json.dumps(p, ensure_ascii=False),),
        )


def _save_tree_state(conn, tree_state):
    """Upsert the single tree_state row."""
    conn.execute('DELETE FROM tree_state WHERE id = 1')
    conn.execute(
        'INSERT INTO tree_state (id, state) VALUES (?, ?)',
        (1, json.dumps(tree_state, ensure_ascii=False)),
    )


_MAX_RETRIES = 5


def update_queue(modifier):
    """Atomically load the queue, call *modifier* on it, and save back.

    *modifier* is a callable that receives the data dict and mutates it in-place.
    The entire load-modify-save cycle runs inside one transaction so concurrent
    callers never overwrite each other's changes.  Retries on SQLite busy/locked
    errors to handle concurrent writers without lost updates.
    """
    for _attempt in range(_MAX_RETRIES):
        try:
            with db.transaction() as conn:
                # Load current state
                rows = conn.execute('SELECT payload FROM proposals ORDER BY id').fetchall()
                data = {
                    'proposals': [json.loads(r['payload']) for r in rows],
                    '_tree_state': _default_tree_state(),
                }
                ts_row = conn.execute('SELECT state FROM tree_state WHERE id = 1').fetchone()
                if ts_row and ts_row['state']:
                    data['_tree_state'] = json.loads(ts_row['state'])

                # Mutate in-place
                modifier(data)

                # Persist
                _save_proposals(conn, data['proposals'])
                _save_tree_state(conn, data['_tree_state'])
            return  # success — break out of retry loop
        except sqlite3.OperationalError as exc:
            # Only retry lock contention; real SQL errors (e.g. 'no such
            # table') can never succeed on retry and must propagate at once.
            if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
                raise
            if _attempt < _MAX_RETRIES - 1:
                time.sleep(0.05 * (2**_attempt))  # exponential back-off
            else:
                raise  # give up after max retries


def save_queue(data):
    """Persist the wrapped queue format ``{proposals: [...], _tree_state: {...}}``.

    Wrapped-dict only: pass the shape :func:`load_queue` returns.  Plain
    lists are no longer accepted (the review layer's
    :func:`queue_manager.save_queue` wraps them first), so non-dict input
    fails loudly instead of silently persisting a malformed queue.
    When ``_tree_state`` is absent, the currently stored tree state is
    preserved.
    """
    if not isinstance(data, dict):
        raise TypeError(
            f'save_queue expects the wrapped dict format '
            f"{{'proposals': [...], '_tree_state': ...}}, got {type(data).__name__}"
        )
    with db.transaction() as conn:
        # Load current tree_state if we have one
        ts_row = conn.execute('SELECT state FROM tree_state WHERE id = 1').fetchone()
        current_ts = _default_tree_state()
        if ts_row and ts_row['state']:
            current_ts = json.loads(ts_row['state'])

        _save_proposals(conn, data.get('proposals', []))
        _save_tree_state(conn, data.get('_tree_state', current_ts))


def append_to_queue(items):
    """Atomically add *items* to the queue."""

    def _modifier(data):
        data['proposals'].extend(items)

    update_queue(_modifier)


def delete_pending_journal_proposals(journal_id, journal_title=None):
    """Drop *pending* queue entries belonging to one journal.

    Used when a sync run is cancelled mid-journal: the journal stays unprocessed,
    so the next run regenerates it — any partial proposals already queued for it
    must go, or the re-run would duplicate them.  Entries with any other status
    (applied/rejected) are never touched, preserving revert linkage.  Matching
    follows the revert tooling's convention: ``_journal_id`` when present,
    falling back to the ``source_journal`` title for older entries.

    Returns the number of removed entries.
    """
    removed = 0

    def _modifier(data):
        nonlocal removed
        kept = []
        for p in data['proposals']:
            jid = p.get('_journal_id')
            matches = (jid is not None and journal_id is not None and str(jid) == str(journal_id)) or (
                jid is None and journal_title is not None and p.get('source_journal') == journal_title
            )
            if matches and p.get('status') == PROPOSAL_STATUS_PENDING:
                removed += 1
            else:
                kept.append(p)
        data['proposals'] = kept

    update_queue(_modifier)
    return removed


# ---------------------------------------------------------------------------
# Applied-batch log (applied_batches table)
# ---------------------------------------------------------------------------


def log_applied_batch(entries):
    """Record one full batch of changes applied by a single review run."""
    if not entries:
        return
    with db.transaction() as conn:
        run_id = _dt.datetime.now(_dt.timezone.utc).isoformat()
        conn.execute(
            'INSERT INTO applied_batches (run_id, entries) VALUES (?, ?)',
            (run_id, json.dumps(entries, ensure_ascii=False)),
        )


def get_last_applied_batch():
    """The most recent not-yet-reverted batch, or None."""
    with db.connect() as conn:
        row = conn.execute(
            'SELECT run_id, entries, reverted FROM applied_batches '
            'WHERE reverted = 0 ORDER BY created_at DESC, run_id DESC LIMIT 1'
        ).fetchone()
        if row is None:
            return None
        return {
            'run_id': row['run_id'],
            'entries': json.loads(row['entries']),
            'reverted': bool(row['reverted']),
        }


def get_applied_batches(include_reverted=False):
    """All applied batches, newest first.

    Each item has ``run_id``/``entries``/``reverted``/``created_at``. By
    default only not-yet-reverted batches are returned -- i.e. the ones the
    revert tooling can still undo.
    """
    with db.connect() as conn:
        if include_reverted:
            rows = conn.execute(
                'SELECT run_id, entries, reverted, created_at FROM applied_batches '
                'ORDER BY created_at DESC, run_id DESC'
            ).fetchall()
        else:
            rows = conn.execute(
                'SELECT run_id, entries, reverted, created_at FROM applied_batches '
                'WHERE reverted = 0 ORDER BY created_at DESC, run_id DESC'
            ).fetchall()
        return [
            {
                'run_id': row['run_id'],
                'entries': json.loads(row['entries']),
                'reverted': bool(row['reverted']),
                'created_at': row['created_at'],
            }
            for row in rows
        ]


def mark_batch_reverted(run_id):
    """Mark a previously-applied batch as reverted."""
    with db.transaction() as conn:
        conn.execute(
            'UPDATE applied_batches SET reverted = 1 WHERE run_id = ?',
            (run_id,),
        )


# ---------------------------------------------------------------------------
# Processed journals (processed_journals table)
# ---------------------------------------------------------------------------


def get_processed_journal_ids():
    """Journal IDs already turned into proposals."""
    with db.connect() as conn:
        rows = conn.execute('SELECT journal_id FROM processed_journals').fetchall()
        return {int(r['journal_id']) for r in rows}


def mark_journal_processed(journal_id, title=None):
    """Mark a journal ID as processed (idempotent)."""
    with db.transaction() as conn:
        conn.execute(
            'INSERT OR IGNORE INTO processed_journals (journal_id, title) VALUES (?, ?)',
            (int(journal_id), title),
        )


def unmark_journal_processed(journal_id=None, title=None):
    """Remove a journal from the processed set so the next sync regenerates
    its proposals. Returns rows deleted.

    Id is preferred; title is a fallback for legacy records (or callers) that
    only know the journal name.
    """
    if journal_id is None and title is None:
        return 0
    with db.transaction() as conn:
        if journal_id is not None:
            cur = conn.execute('DELETE FROM processed_journals WHERE journal_id = ?', (int(journal_id),))
            if cur.rowcount:
                return cur.rowcount
        if title is not None:
            cur = conn.execute('DELETE FROM processed_journals WHERE title = ?', (title,))
            return cur.rowcount
    return 0


# ---------------------------------------------------------------------------
# Per-entity sync outcomes (sync_entity_results table)
# ---------------------------------------------------------------------------


def record_entity_result(journal_name, entity_name, status, error_message=None, run_id=None):
    """Upsert the latest sync outcome for one (journal, entity) pair.

    ``status`` is one of 'done', 'skipped', 'error'.  The web UI records this
    during sync so the Sync tab can offer regeneration of entities the LLM
    skipped (no proposal was queued for them) — even after a page reload.
    """
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO sync_entity_results
                   (journal_name, entity_name, status, error_message, run_id, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (journal_name, entity_name) DO UPDATE SET
                   status        = excluded.status,
                   error_message = excluded.error_message,
                   run_id        = excluded.run_id,
                   updated_at    = excluded.updated_at""",
            (
                journal_name,
                entity_name,
                status,
                error_message,
                run_id,
                _dt.datetime.now(_dt.timezone.utc).isoformat(),
            ),
        )


def get_entity_results(status=None, journal_name=None, limit=None):
    """Persisted per-entity sync outcomes, newest first.

    Returns a list of dicts with keys ``journal_name``, ``entity_name``,
    ``status``, ``error_message``, ``run_id``, ``updated_at``.
    """
    sql = 'SELECT journal_name, entity_name, status, error_message, run_id, updated_at FROM sync_entity_results'
    clauses, params = [], []
    if status:
        clauses.append('status = ?')
        params.append(status)
    if journal_name:
        clauses.append('journal_name = ?')
        params.append(journal_name)
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY updated_at DESC, journal_name, entity_name'
    if limit:
        sql += ' LIMIT ?'
        params.append(int(limit))
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]
