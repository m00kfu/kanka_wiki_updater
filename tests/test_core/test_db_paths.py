"""Tests for explicit-path support in core.db (S-N1).

Every entry point (``db_path``, ``connect``, ``init_db``, ``transaction``)
accepts an optional path so callers can target a database other than
``{config.DATA_DIR}/kanka_wiki_updater.db`` without mutating global config.
Defaults must preserve the original behaviour exactly.
"""

import os

import pytest

from kanka_wiki_updater.core import config, db


@pytest.fixture(autouse=True)
def _isolate_default_db(tmp_path, monkeypatch):
    """Point the *default* DB at a fresh file; clean the pool before/after."""
    monkeypatch.setattr(config, 'DATA_DIR', str(tmp_path))
    db.close_all()
    yield
    db.close_all()


# ---------------------------------------------------------------------------
# db_path
# ---------------------------------------------------------------------------


def test_db_path_default_uses_config_data_dir(tmp_path):
    assert db.db_path() == os.path.join(str(tmp_path), 'kanka_wiki_updater.db')


def test_db_path_default_is_pure(tmp_path, monkeypatch):
    """db_path() only resolves: it must NOT create the directory."""
    missing = tmp_path / 'nested' / 'data'
    monkeypatch.setattr(config, 'DATA_DIR', str(missing))
    result = db.db_path()
    assert result == os.path.join(str(missing), 'kanka_wiki_updater.db')
    assert not missing.exists()


def test_db_path_explicit_data_dir(tmp_path):
    target = tmp_path / 'custom'
    result = db.db_path(str(target))
    assert result == os.path.join(str(target), 'kanka_wiki_updater.db')
    assert not target.exists()  # pure resolution — no side effects


def test_connect_creates_missing_parent_dir_default(tmp_path, monkeypatch):
    """connect() ensures the parent dir exists for the default-resolved path."""
    missing = tmp_path / 'nested' / 'data'
    monkeypatch.setattr(config, 'DATA_DIR', str(missing))
    db.connect()
    assert missing.is_dir()


def test_connect_creates_missing_parent_dir_explicit(tmp_path):
    """connect() also creates the parent dir for explicit paths."""
    path = tmp_path / 'deep' / 'nested' / 'db.sqlite3'
    db.connect(str(path))
    assert (tmp_path / 'deep' / 'nested').is_dir()


# ---------------------------------------------------------------------------
# connect / pool isolation
# ---------------------------------------------------------------------------


def test_connect_explicit_paths_are_pool_isolated(tmp_path):
    db_a = tmp_path / 'a' / 'db.sqlite3'
    db_b = tmp_path / 'b' / 'db.sqlite3'
    db.init_db(str(db_a))
    db.init_db(str(db_b))

    conn_a = db.connect(str(db_a))
    conn_b = db.connect(str(db_b))
    assert conn_a is not conn_b

    conn_a.execute('CREATE TABLE t_a (x INTEGER)')
    conn_b.execute('CREATE TABLE t_b (x INTEGER)')
    conn_a.execute('INSERT INTO t_a VALUES (1)')

    # Same thread, same path → cached instance.
    assert db.connect(str(db_a)) is conn_a
    # The default DB (different file) has neither table.
    default_conn = db.connect()
    for name in ('t_a', 't_b'):
        rows = default_conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchall()
        assert rows == []


def test_connect_explicit_path_caches_per_path(tmp_path):
    path = str(tmp_path / 'x.sqlite3')
    db.init_db(path)
    first = db.connect(path)
    second = db.connect(path)
    assert first is second


# ---------------------------------------------------------------------------
# init_db / transaction with explicit path
# ---------------------------------------------------------------------------


def test_init_db_explicit_path_creates_parent_dir(tmp_path):
    path = tmp_path / 'deep' / 'nested' / 'db.sqlite3'
    db.init_db(str(path))
    assert path.is_file()
    conn = db.connect(str(path))
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    assert row['value'] == '1'


def test_transaction_explicit_path_writes_only_target(tmp_path):
    db.init_db()  # default DB ready
    other = str(tmp_path / 'other.sqlite3')
    db.init_db(other)

    with db.transaction(other) as conn:
        conn.execute('INSERT INTO proposals (payload) VALUES (?)', ('{}',))

    with db.transaction() as conn:
        count_default = conn.execute('SELECT COUNT(*) AS c FROM proposals').fetchone()['c']
    with db.connect(other) as conn:
        count_other = conn.execute('SELECT COUNT(*) AS c FROM proposals').fetchone()['c']

    assert count_default == 0
    assert count_other == 1


def test_transaction_explicit_path_rolls_back_on_error(tmp_path):
    other = str(tmp_path / 'rb.sqlite3')
    db.init_db(other)
    with pytest.raises(RuntimeError), db.transaction(other) as conn:
        conn.execute('INSERT INTO proposals (payload) VALUES (?)', ('{}',))
        raise RuntimeError('boom')
    with db.connect(other) as conn:
        assert conn.execute('SELECT COUNT(*) AS c FROM proposals').fetchone()['c'] == 0
