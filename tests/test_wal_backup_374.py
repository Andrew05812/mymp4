"""3.7.4 — WAL-aware online backup/restore through the APP-LEVEL helpers
(``app.core.backup``), the same code ``POST /api/backup/*`` calls in production.

Covers what a deployment/rollback depends on:
  * ``create_backup`` degrades cleanly when the external script is absent
    (no crash, a structured error -- the test-env redirects it to a missing path);
  * ``restore_plan`` validates a backup, produces the operator steps + rollback,
    and takes a **safety snapshot** that is genuinely WAL-aware: data committed
    to the WAL (not yet checkpointed into the main file) is present in the
    safety copy;
  * error cases: missing backup file, corrupt (non-SQLite) backup;
  * ``backup_info`` works with no backups and with backups present.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.core import backup as bkm
from app.core.db import Database


def _event_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]


def test_create_backup_missing_script_is_clean_error(db):
    # conftest redirects BACKUP_SCRIPT to a non-existent temp path; create_backup
    # must report a structured error, not raise.
    res = bkm.create_backup()
    assert res["ok"] is False
    assert "script not found" in res.get("error", "")


def test_restore_plan_valid_backup_and_wal_safety_snapshot(db, tmp_path):
    # a valid backup file (a small v8 DB)
    good = tmp_path / "good.db"
    gc = sqlite3.connect(str(good))
    Database(gc)
    gc.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (1,'X',11,30)")
    gc.commit()
    gc.close()

    # live DB in WAL mode; commit data that lives in the WAL (no checkpoint)
    db.conn.execute("PRAGMA journal_mode=WAL")
    db.conn.execute(
        "INSERT INTO events(ts,etype,source_id,tg_msg_id,status) VALUES (1,'e',-1,1,'ok')")
    db.conn.commit()

    plan = bkm.restore_plan(db, str(good))
    assert plan["ok"] is True, plan
    assert plan["integrity"] == "ok"
    assert plan["safety_backup"] and Path(plan["safety_backup"]).is_file()
    assert plan["rollback"]
    assert any("systemctl stop" in s for s in plan["steps"])
    assert any("systemctl start" in s for s in plan["steps"])

    # the safety snapshot is WAL-aware: it captured the WAL-committed event that
    # has NOT been checkpointed into the live main file yet.
    sc = sqlite3.connect(plan["safety_backup"])
    assert _event_count(sc) == 1
    sc.close()


def test_restore_plan_missing_backup(db, tmp_path):
    plan = bkm.restore_plan(db, str(tmp_path / "nope.db"))
    assert plan["ok"] is False and "not found" in plan["error"]


def test_restore_plan_corrupt_backup(db, tmp_path):
    bad = tmp_path / "corrupt.db"
    bad.write_bytes(b"not-a-sqlite-database-file....................")
    plan = bkm.restore_plan(db, str(bad))
    assert plan["ok"] is False and "integrity" in plan["error"]


def test_backup_info_empty_then_with_backup(db, monkeypatch, tmp_path):
    # point BACKUP_DIR at an empty temp dir -> zero backups, no crash
    bdir = tmp_path / "bdir"
    bdir.mkdir()
    monkeypatch.setattr(bkm, "BACKUP_DIR", bdir)
    info = bkm.backup_info(db)
    assert info["count"] == 0 and info["latest"] is None

    # drop a backup in place -> it is listed newest-first with an integrity result
    b = bdir / "one.db"
    bc = sqlite3.connect(str(b))
    Database(bc)
    bc.commit()
    bc.close()
    info = bkm.backup_info(db)
    assert info["count"] == 1
    assert info["latest"]["name"] == "one.db"
    assert info["last_integrity"] == "ok"
