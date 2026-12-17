"""SQLite-backed persistence for kanka_wiki_updater state.

Provides a thread-local connection pool, schema initialisation helpers, and
a context-manager that auto-commits on success / rolls back on exception.
"""

import os
import sqlite3
import threading
from contextlib import suppress

from . import config

# ---------------------------------------------------------------------------
# Schema (all tables for Phases 1-3 so no future DDL changes are needed)
# ---------------------------------------------------------------------------

SCHEMA = """\
CREATE TABLE IF NOT EXISTS proposals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    payload    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tree_state (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    state    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS applied_batches (
    run_id      TEXT PRIMARY KEY,
    entries     TEXT NOT NULL,
    reverted    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS processed_journals (
    journal_id   INTEGER PRIMARY KEY,
    title        TEXT
);

CREATE TABLE IF NOT EXISTS known_relation_types (
    label   TEXT PRIMARY KEY,
    count   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_entity_results (
    journal_name  TEXT NOT NULL,
    entity_name   TEXT NOT NULL,
    status        TEXT NOT NULL,
    error_message TEXT,
    run_id        TEXT,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (journal_name, entity_name)
);
"""


def db_path(data_dir: str | None = None) -> str:
    """Return the absolute path to the SQLite database file.

    *data_dir* defaults to ``config.DATA_DIR``.  Pure path resolution: the
    directory is **not** created here — :func:`connect` creates the parent
    directory when it actually opens a connection.
    """
    base = data_dir if data_dir is not None else config.DATA_DIR
    return os.path.join(base, 'kanka_wiki_updater.db')


# ---------------------------------------------------------------------------
# Thread-local connection pool
# ---------------------------------------------------------------------------

_local = threading.local()


def connect(path: str | None = None):
    """Return a cached *sqlite3.Connection* for the current thread.

    *path* is a full database-file path; ``None`` (the default) resolves to
    :func:`db_path` (``{config.DATA_DIR}/kanka_wiki_updater.db``).  The
    thread-local pool is keyed by resolved path, so one thread may hold
    connections to several databases at once.  An explicit *path* is used
    as-is; the parent directory is created if missing (same as for the
    default-resolved path), so no prior :func:`init_db` call is needed for
    directory creation.

    First call creates and configures the connection; subsequent calls in the
    same thread return the cached instance.  Use as a context manager::

        with db.connect() as conn:
            conn.execute("INSERT ...")
        # committed automatically; rolled back on exception

    Note: the bare connection CM above uses sqlite3's implicit transaction
    handling and does *not* take the reserved lock.  Writers doing
    read-modify-write cycles should prefer :func:`transaction`, which starts
    an explicit ``BEGIN IMMEDIATE`` and serializes against other writers.
    """
    if path is None:
        path = db_path()
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    if not hasattr(_local, 'connections'):
        _local.connections = {}
    if path in _local.connections:
        return _local.connections[path]

    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA busy_timeout=5000')
    _local.connections[path] = conn
    return conn


class _connection_manager:
    """Context manager that commits on success, rolls back on exception.

    Starts an explicit ``BEGIN IMMEDIATE`` transaction so that writers
    acquire a reserved lock immediately and serialize against each other,
    preventing lost updates in read-modify-write patterns (e.g. concurrent
    ``append_to_queue`` calls).
    """

    def __init__(self, path: str | None = None):
        self._conn = None
        self._path = path

    # pylint: disable=invalid-name
    def __enter__(self):
        self._conn = connect(self._path)
        self._conn.execute('BEGIN IMMEDIATE')
        return self._conn

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self._conn.rollback()
        else:
            self._conn.commit()
        return False


def init_db(path: str | None = None):
    """Create all tables and seed the schema_version meta row.

    *path* is a full database-file path; ``None`` (the default) resolves to
    :func:`db_path`.  The parent directory of the database file is created
    if missing (handled by :func:`connect` via the transaction).
    """
    with transaction(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            'INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)',
            ('schema_version', '1'),
        )


def reset_db():
    """Drop all seven tables.  Used by Phase 3's ``reset_to_first``."""
    with transaction() as conn:
        conn.execute('DROP TABLE IF EXISTS proposals')
        conn.execute('DROP TABLE IF EXISTS tree_state')
        conn.execute('DROP TABLE IF EXISTS meta')
        conn.execute('DROP TABLE IF EXISTS applied_batches')
        conn.execute('DROP TABLE IF EXISTS processed_journals')
        conn.execute('DROP TABLE IF EXISTS known_relation_types')
        conn.execute('DROP TABLE IF EXISTS sync_entity_results')


def close_all():
    """Close all connections cached **by the calling thread** (test hygiene).

    The connection pool is thread-local, so connections cached by other,
    still-live threads are not closed here; they are reclaimed when those
    threads exit.  All current callers run this on the thread that opened
    the connections.
    """
    conns = getattr(_local, 'connections', None)
    if conns:
        for c in conns.values():
            with suppress(sqlite3.ProgrammingError):
                c.close()
        _local.connections.clear()


# ---------------------------------------------------------------------------
# Convenience context manager (module-level function returning a CM)
# ---------------------------------------------------------------------------


def transaction(path: str | None = None):
    """Return a context manager that commits on success, rolls back on error.

    *path* is a full database-file path; ``None`` (the default) targets the
    database resolved by :func:`db_path`.
    """
    return _connection_manager(path)
