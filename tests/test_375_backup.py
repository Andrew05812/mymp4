"""3.7.5 §7 — rollback must "preserve first": before restoring the OLD (3.5.8)
version, the CURRENT (migrated, in-use) database is WAL-snapshotted so that
ANY data created during the 3.7.x window is not lost.

This test proves the primitive the rollback depends on:
  * a live (WAL-mode, already-migrated) DB that carries BOTH pre-existing data
    (sources/queue/events/sent) AND new 3.7.5 data (posts/accounts/allowed_users);
  * a WAL-aware online snapshot taken via the official SQLite backup API is a
    consistent point-in-time copy:
      - integrity_check + foreign_key_check clean;
      - does NOT include writes committed after the snapshot (true point-in-time);
      - preserves EVERY pre-existing row AND every new 3.7.5 row (old + new);
      - schema_version is correct;
  * restoring that snapshot (re-opening it through the app, idempotently) is
    data-equal and FK-clean.

That is exactly what makes "roll back to 3.5.8 from the pre-upgrade backup" safe
while keeping a usable copy of everything created since the upgrade.
"""
from __future__ import annotations

import sqlite3
import time

from app.core import password_auth as pa
from app.core.db import CURRENT_VERSION, Database


def _connect(path) -> sqlite3.Connection:
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    return c


def test_preserve_first_snapshot_keeps_old_and_new_data(tmp_path):
    dbfile = tmp_path / "live.db"
    conn = _connect(dbfile)
    conn.execute("PRAGMA journal_mode=WAL")
    Database(conn)  # migrate to current
    now = time.time()

    # --- OLD data (pre-existing, as in production v6 -> migrated) -----------
    conn.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (1,'Кино',11,30)")
    conn.execute("INSERT INTO sources(channel_id,category_id) VALUES (-100100,1)")
    conn.execute("INSERT INTO sent(chat_id,msg_id) VALUES (-100100,900001)")
    for i in range(200):
        conn.execute("INSERT INTO events(ts,etype,source_id,tg_msg_id,status) VALUES (?,?,?,?,?)",
                     (now - i, "video.enqueued", -100100, 700000 + i, "ok"))
    for i in range(100):
        conn.execute(
            "INSERT INTO queue(source_id,tg_msg_id,media_type,detected_at,enqueued_at,"
            "status,destination,idempotency) VALUES (?,?,?,?,?,?,?,?)",
            (-100100, 800000 + i, "video", now - 500 + i, now - 499 + i, "pending", 1001, f"q-{i}"))
    conn.commit()

    # --- NEW 3.7.5 data (created during the upgrade/usage window) -----------
    acc = pa.Access(conn, owner_id=100)
    acc.add_user(200, username="newbie")          # allow-list row
    conn.execute(
        "INSERT INTO accounts(username,user_id,status,created_at) VALUES ('primary',1,'active',?)",
        (now,))
    conn.execute(
        "INSERT INTO posts(source_id,origin_chat,origin_msg_id,kind,media_type,ts) "
        "VALUES (-100100,-100100,1,'video','video',?)", (now,))
    conn.commit()

    # --- PRESERVE FIRST: WAL-aware snapshot (pre-rollback safety copy) ------
    snap = tmp_path / "preserve_first.db"
    dest = sqlite3.connect(str(snap))
    conn.backup(dest)  # official SQLite online backup API (WAL-aware, safe while live)
    dest.close()
    # a write committed AFTER the snapshot must NOT be in the snapshot
    conn.execute("INSERT INTO meta(key,value) VALUES('post_snap','1')")
    conn.commit()

    sc = _connect(snap)
    assert sc.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert sc.execute("PRAGMA foreign_key_check").fetchall() == []
    # point-in-time: not the post-snapshot write
    assert sc.execute("SELECT value FROM meta WHERE key='post_snap'").fetchone() is None
    # OLD data preserved
    assert sc.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 200
    assert sc.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 100
    assert sc.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1
    assert sc.execute("SELECT COUNT(*) FROM sent").fetchone()[0] == 1
    # NEW 3.7.5 data preserved (the whole point of preserve-first)
    assert sc.execute("SELECT COUNT(*) FROM allowed_users").fetchone()[0] == 1
    assert sc.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    assert sc.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
    assert sc.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(CURRENT_VERSION)
    sc.close()

    # --- RESTORE: re-open the snapshot through the app (idempotent) ----------
    rc = _connect(snap)
    Database(rc)  # already v9 -> no-op, proves it's a valid, usable DB
    assert rc.execute("PRAGMA foreign_key_check").fetchall() == []
    assert rc.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 200
    assert rc.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 100
    assert rc.execute("SELECT COUNT(*) FROM allowed_users").fetchone()[0] == 1
    assert rc.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    assert rc.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
    assert rc.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(CURRENT_VERSION)
    rc.close()
    conn.close()


def test_preserve_first_survives_restart_reopen(tmp_path):
    """The preserve-first snapshot is a standalone file: opening it fresh (as a
    'restart') yields the identical, intact data — it is not dependent on the
    live DB's WAL/SHM side files."""
    dbfile = tmp_path / "live.db"
    conn = _connect(dbfile)
    conn.execute("PRAGMA journal_mode=WAL")
    Database(conn)
    conn.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (1,'Кино',11,30)")
    conn.execute("INSERT INTO sources(channel_id,category_id) VALUES (-1,1)")
    conn.execute("INSERT INTO posts(source_id,origin_chat,origin_msg_id,kind,media_type,ts) "
                 "VALUES (-1,-1,1,'video','video',1000.0)")
    conn.commit()
    snap = tmp_path / "pf2.db"
    dest = sqlite3.connect(str(snap))
    conn.backup(dest)
    dest.close()
    # move the snapshot to a brand-new dir (away from the live WAL/SHM files)
    moved = tmp_path / "moved" / "pf2.db"
    moved.parent.mkdir()
    snap.rename(moved)
    conn.close()
    c2 = _connect(moved)
    assert c2.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c2.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
    assert c2.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1
    c2.close()
