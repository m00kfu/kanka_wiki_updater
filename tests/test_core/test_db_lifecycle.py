"""Lifecycle tests for core.db: transaction commit/rollback, reset_db, close_all.

Path plumbing, pool isolation, and connect() caching semantics are covered in
test_db_paths.py and are deliberately not duplicated here.  The state_db
fixture (tests/conftest.py) points the default DB at a fresh tmp_path file
and handles close_all() hygiene around each test.
"""

import sqlite3

import pytest

from kanka_wiki_updater.core import db

ALL_TABLES = {
    'proposals',
    'tree_state',
    'meta',
    'applied_batches',
    'processed_journals',
    'known_relation_types',
    'sync_entity_results',
}


def _user_tables(conn):
    """Non-internal table names currently in sqlite_master."""
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    return {r['name'] for r in rows}


def _meta_value(key):
    """Read a meta value through a fresh raw connection (bypasses the pool)."""
    raw = sqlite3.connect(db.db_path())
    raw.row_factory = sqlite3.Row
    try:
        row = raw.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else None
    finally:
        raw.close()


# ── transaction() commit / rollback on the default path ────────────────────


def test_transaction_commits_on_success(state_db):
    """Writes inside a successful transaction are visible from a fresh connection."""
    with db.transaction() as conn:
        conn.execute('INSERT INTO meta (key, value) VALUES (?, ?)', ('commit_probe', 'yes'))

    assert _meta_value('commit_probe') == 'yes'


def test_transaction_rolls_back_on_error_default_path(state_db):
    """An exception inside the transaction undoes every write (default path)."""
    with pytest.raises(RuntimeError), db.transaction() as conn:
        conn.execute('INSERT INTO meta (key, value) VALUES (?, ?)', ('rb_probe', 'x'))
        raise RuntimeError('boom')

    assert _meta_value('rb_probe') is None


# ── reset_db() ─────────────────────────────────────────────────────────────


def test_reset_db_drops_all_seven_tables(state_db):
    # Sanity: init_db created all seven tables.
    assert ALL_TABLES.issubset(_user_tables(db.connect()))

    db.reset_db()

    remaining = _user_tables(db.connect())
    assert not (ALL_TABLES & remaining)
    # sqlite_master holds no user tables at all after the reset.
    assert remaining == set()


# ── close_all() ────────────────────────────────────────────────────────────


def test_close_all_closes_cached_connections_and_clears_pool(state_db):
    conn = db.connect()  # cached instance (opened by init_db)
    db.close_all()

    # Thread-local pool cleared.
    assert not getattr(db._local, 'connections', None)
    # The cached connection is really closed.
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute('SELECT 1')


def test_close_all_then_connect_returns_new_connection(state_db):
    old = db.connect()
    db.close_all()
    new = db.connect()
    assert new is not old


def test_close_all_twice_is_safe(state_db):
    db.connect()
    db.close_all()
    db.close_all()  # must not raise


def test_close_all_suppresses_programming_error(state_db):
    """close_all() tolerates connections that are already closed."""
    conn = db.connect()
    conn.close()  # already closed — close_all's c.close() would raise
    db.close_all()  # sqlite3.ProgrammingError suppressed, pool still cleared
    assert not getattr(db._local, 'connections', None)
