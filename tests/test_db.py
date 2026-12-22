"""Tests for the schema layer (migrations, categories, assignments)."""
from __future__ import annotations

import sqlite3

import pytest

from app.core.db import CURRENT_VERSION, Database


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_migration_creates_expected_tables(db: Database) -> None:
    tables = _tables(db.conn)
    assert {"categories", "sources", "sent", "meta"}.issubset(tables)
    assert "channels" not in tables


def test_current_version_recorded(db: Database) -> None:
    row = db.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    assert row is not None
    assert int(row["value"]) == CURRENT_VERSION


def test_old_channels_db_migrates_preserving_assignments(tmp_path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=5)
    conn.executescript(
        """
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            topic_id INTEGER NOT NULL,
            min_seconds INTEGER NOT NULL DEFAULT 30
        );
        CREATE TABLE channels (
            channel_id INTEGER PRIMARY KEY,
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE
        );
        CREATE TABLE sent (
            chat_id INTEGER NOT NULL,
            msg_id INTEGER NOT NULL,
            PRIMARY KEY(chat_id, msg_id)
        );
        INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (1,'JAV',10,30);
        INSERT INTO channels(channel_id,category_id) VALUES (-100111,1);
        INSERT INTO channels(channel_id,category_id) VALUES (-100222,1);
        INSERT INTO sent(chat_id,msg_id) VALUES (-100111,5);
        """
    )
    conn.commit()
    conn.close()

    migrated = sqlite3.connect(str(path), check_same_thread=False, timeout=5)
    migrated.row_factory = sqlite3.Row
    Database(migrated)
    rows = migrated.execute("SELECT channel_id, category_id FROM sources ORDER BY category_id, channel_id DESC").fetchall()
    assert [dict(r) for r in rows] == [
        {"channel_id": -100111, "category_id": 1},
        {"channel_id": -100222, "category_id": 1},
    ]
    assert migrated.execute("SELECT count(*) FROM sent").fetchone()[0] == 1
    assert "channels" not in _tables(migrated)
    migrated.close()


def test_migration_is_idempotent(db: Database) -> None:
    Database(db.conn)
    Database(db.conn)
    assert "sources" in _tables(db.conn) and "channels" not in _tables(db.conn)


def test_create_category(db: Database) -> None:
    cid = db.create_category("Movies", topic_id=42, min_seconds=30)
    row = db.get_category(cid)
    assert row["name"] == "Movies"
    assert row["topic_id"] == 42
    assert row["min_seconds"] == 30
    assert row["source_count"] == 0


def test_update_category(db: Database) -> None:
    cid = db.create_category("A", topic_id=1, min_seconds=5)
    db.update_category(cid, "B", topic_id=2, min_seconds=60)
    row = db.get_category(cid)
    assert (row["name"], row["topic_id"], row["min_seconds"]) == ("B", 2, 60)


def test_delete_category_removes_assignments(db: Database) -> None:
    cid = db.create_category("C", topic_id=9, min_seconds=30)
    db.set_assignment(-100123, cid)
    n = db.delete_category(cid)
    assert n == 1
    assert db.get_category(cid) is None
    assert db.assignment_for(-100123) is None


def test_assign_and_unassign(db: Database) -> None:
    cid = db.create_category("D", topic_id=5, min_seconds=30)
    db.set_assignment(-100777, cid)
    assert db.assignment_for(-100777) == cid
    db.unassign(-100777)
    assert db.assignment_for(-100777) is None


def test_assignment_for_imported_source_without_category(db: Database) -> None:
    """PRODUCTION REGRESSION (284 crashes/day on 3.14.3): sources.category_id
    is NULLABLE (imported sources that are not categorized yet — the very
    state all_assignments() already guards against). assignment_for() used to
    do `int(row["category_id"])` unguarded, so ANY new message from an
    imported-but-uncategorized channel crashed the capture handler with
    `TypeError: int() argument ... not 'NoneType'` and the message was never
    processed. Correct semantics: a row with no category is simply UNASSIGNED
    -> None, never an exception."""
    db.conn.execute(
        "INSERT OR REPLACE INTO sources(channel_id, category_id) "
        "VALUES (-100888, NULL)")
    db.conn.commit()
    assert db.assignment_for(-100888) is None  # unassigned, NOT a crash
    assert -100888 not in db.all_assignments()


def test_assign_unknown_category_raises(db: Database) -> None:
    with pytest.raises(ValueError):
        db.set_assignment(-100999, 12345)


def test_bulk_assign(db: Database) -> None:
    cid = db.create_category("E", topic_id=7, min_seconds=30)
    db.bulk_assign([-1001, -1002, -1003], cid)
    assert db.assignment_for(-1002) == cid


def test_bulk_unassign(db: Database) -> None:
    cid = db.create_category("F", topic_id=8, min_seconds=30)
    db.bulk_assign([-1001, -1002, -1003], cid)
    db.bulk_unassign([-1001, -1003])
    assert db.assignment_for(-1002) == cid
    assert db.assignment_for(-1001) is None


def test_migration_v3_creates_archived_table(db: Database) -> None:
    tables = _tables(db.conn)
    assert "archived" in tables
    row = db.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    assert int(row["value"]) >= 3


def test_archive_and_restore(db: Database) -> None:
    db.archive(-100500)
    assert db.is_archived(-100500) is True
    assert -100500 in db.archived_set()
    db.restore(-100500)
    assert db.is_archived(-100500) is False
    assert -100500 not in db.archived_set()


def test_archive_preserves_category(db: Database) -> None:
    cid = db.create_category("C", topic_id=9, min_seconds=30)
    db.set_assignment(-100600, cid)
    db.archive(-100600)
    # category assignment preserved
    assert db.assignment_for(-100600) == cid
    assert db.is_archived(-100600) is True


def test_bulk_archive_restore(db: Database) -> None:
    db.bulk_archive([-1001, -1002, -1003])
    assert db.archived_set() == {-1001, -1002, -1003}
    db.bulk_restore([-1001, -1003])
    assert db.archived_set() == {-1002}
