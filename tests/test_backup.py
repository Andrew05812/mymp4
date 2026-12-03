"""Tests for backup inspection and restore plan."""
from __future__ import annotations

import sqlite3

import pytest

from app.core import backup


@pytest.fixture(autouse=True)
def _isolate_backup_paths(tmp_path, monkeypatch):
    """D8: keep backup lists, safety snapshots and DATA_DIR inside tmp_path.
    Without this the tests would write into the production data dir."""
    bdir = tmp_path / "backups"
    bdir.mkdir()
    ddir = tmp_path / "data"
    ddir.mkdir()
    monkeypatch.setattr(backup, "BACKUP_DIR", bdir)
    monkeypatch.setattr(backup, "DATA_DIR", ddir)


def test_restore_plan_rejects_missing(tmp_path, db):
    plan = backup.restore_plan(db, str(tmp_path / "nope.db"))
    assert plan["ok"] is False


def test_restore_plan_valid_backup(tmp_path, db):
    db.create_category("C", topic_id=1, min_seconds=30)
    # create a valid sqlite backup file
    bp = tmp_path / "backup.db"
    s = sqlite3.connect(str(bp))
    s.execute("CREATE TABLE t(x)")
    s.commit()
    s.close()
    # restore_plan makes a safety snapshot of the live DB and validates
    plan = backup.restore_plan(db, str(bp))
    assert plan["ok"] is True
    assert plan["integrity"] == "ok"
    assert plan["safety_backup"]
    assert any("systemctl stop tg-video" in s for s in plan["steps"])


def test_restore_plan_rejects_corrupt(tmp_path, db):
    bp = tmp_path / "bad.db"
    with open(str(bp), "w") as f:
        f.write("not a database")
    plan = backup.restore_plan(db, str(bp))
    assert plan["ok"] is False

def test_backup_info_lists_backups(tmp_path, db):
    f1 = tmp_path / "backups" / "data-1.sqlite3"
    s = sqlite3.connect(str(f1))
    s.execute("CREATE TABLE t(x)")
    s.commit()
    s.close()
    info = backup.backup_info(db)
    assert info["count"] == 1
    assert [b["name"] for b in info["backups"]] == ["data-1.sqlite3"]
    assert info["latest"]["name"] == "data-1.sqlite3"
    assert info["last_integrity"] == "ok"
