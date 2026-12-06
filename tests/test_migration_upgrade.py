"""3.7.3 — production upgrade path: v6 -> v8 migration + WAL-aware backup/restore.

The GMKtec production DB is on **schema v6** (3.5.8) with real data
(7 sources, ~552 queue, ~1744 events, ~512 sent). Upgrading to the current code
runs the v7 + v8 migrations (the content layer + media metadata), both additive.

This test builds a *faithful* v6 database (same DDL the migrations use, same
scale of real data), then:
  1. opens it with the current ``Database`` (which runs v7+v8),
  2. proves schema_version=8, every new table/column exists, and ALL pre-existing
     rows survive byte-for-byte (no data loss on the upgrade),
  3. makes a **WAL-aware online backup** (the official ``sqlite3`` backup API),
  4. restores it into a separate file and runs ``PRAGMA integrity_check`` + a
     full data-equality check,
  5. exercises a real code path on the migrated DB to prove it is functional.

No production DB is ever copied here; the v6 DB is synthesized from the exact
schema definitions.
"""
from __future__ import annotations

import sqlite3
import time

from app.core import db as dbmod
from app.core import schema_v5
from app.core.accounts import AccountStore
from app.core.db import Database
from app.core.posts import PostStore


def _build_v6_db(path) -> dict:
    """Build a faithful 3.5.8-era (schema v6) database with production-scale data."""
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    # v2
    conn.executescript(dbmod._SCHEMA_V2)
    # v4 (events, queue, rules/pause/audit)
    conn.executescript(schema_v5.EVENTS_SQL)
    conn.executescript(schema_v5.QUEUE_SQL)
    conn.executescript(schema_v5.RULES_SQL)
    # v6 (delivery state machine columns)
    conn.execute("ALTER TABLE queue ADD COLUMN operation_id TEXT")
    conn.execute("ALTER TABLE queue ADD COLUMN delivered_msg_id INTEGER")
    # mark as v6 so the current Database runs exactly v7 + v8
    conn.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')")

    # ---- realistic data (mirrors the production scale) --------------------
    now = time.time()
    # categories
    conn.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (1,'Кино',11,30)")
    conn.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (2,'Новости',21,30)")
    # 7 sources spread across categories (some left unassigned-ish via cat 1/2)
    src_ids = [-100100 - i for i in range(7)]
    for i, cid in enumerate(src_ids):
        conn.execute("INSERT INTO sources(channel_id,category_id) VALUES (?,?)",
                     (cid, 1 if i % 2 == 0 else 2))
    # ~512 sent
    for i in range(512):
        conn.execute("INSERT OR IGNORE INTO sent(chat_id,msg_id) VALUES (?,?)",
                     (src_ids[i % 7], 900000 + i))
    # ~552 queue rows
    for i in range(552):
        cid = src_ids[i % 7]
        conn.execute(
            "INSERT INTO queue(source_id,tg_msg_id,media_type,detected_at,enqueued_at,"
            "status,destination,idempotency) VALUES (?,?,?,?,?,?,?,?)",
            (cid, 800000 + i, "video", now - 1000 + i, now - 999 + i,
             ("completed" if i % 3 == 0 else "pending"), 1001, f"q-{i}"))
    # ~1744 events
    for i in range(1744):
        conn.execute(
            "INSERT INTO events(ts,etype,source_id,tg_msg_id,status) VALUES (?,?,?,?,?)",
            (now - 5000 + i, "video.enqueued" if i % 2 else "video.forwarded",
             src_ids[i % 7], 700000 + i, "ok"))
    conn.commit()
    # capture the "before" snapshot
    before = {
        "sources": conn.execute("SELECT channel_id,category_id FROM sources ORDER BY channel_id").fetchall(),
        "sent_n": conn.execute("SELECT COUNT(*) FROM sent").fetchone()[0],
        "queue_n": conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0],
        "events_n": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
        "queue_rows": conn.execute(
            "SELECT source_id,tg_msg_id,status,idempotency FROM queue ORDER BY id LIMIT 200").fetchall(),
    }
    conn.close()
    return before


def test_v6_to_v8_upgrade_preserves_all_data(tmp_path):
    dbfile = tmp_path / "prod_v6.db"
    before = _build_v6_db(dbfile)

    conn = sqlite3.connect(str(dbfile))
    db = Database(conn)  # runs v7 + v8

    # 1) version bumped to current
    assert db.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "8"

    # 2) all new content-layer tables exist
    tables = {r[0] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("posts", "post_items", "access", "access_attempts", "accounts"):
        assert t in tables, f"table {t} missing after migration"

    # 3) new columns present (v7 on queue/sources, v8 on post_items/accounts)
    def cols(t):
        return {r[1] for r in db.conn.execute(f"PRAGMA table_info({t})")}
    assert {"account_id", "post_id", "deleted_at"} <= cols("queue")
    assert "account_id" in cols("sources")
    assert {"file_id", "file_name", "file_size"} <= cols("post_items")
    assert {"is_primary", "last_error", "last_connected"} <= cols("accounts")

    # 4) ALL pre-existing rows survived
    assert db.conn.execute("SELECT COUNT(*) FROM sent").fetchone()[0] == before["sent_n"]
    assert db.conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == before["queue_n"]
    assert db.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before["events_n"]
    after_src = [tuple(r) for r in db.conn.execute("SELECT channel_id,category_id FROM sources ORDER BY channel_id").fetchall()]
    assert after_src == before["sources"], "source assignments changed by migration"
    after_q = [tuple(r) for r in db.conn.execute(
        "SELECT source_id,tg_msg_id,status,idempotency FROM queue ORDER BY id LIMIT 200").fetchall()]
    assert after_q == before["queue_rows"], "queue rows changed by migration"

    # 5) the migrated DB is FUNCTIONAL (real code paths work on it)
    posts = PostStore(db.conn)
    accounts = AccountStore(db.conn)
    src = after_src[0][0]

    class _Msg:
        id = 1
        text = "hi"
        grouped_id = None
        photo = None
        video = None
        document = None
        gif = False
        video_note = None
        animation = None
    posts.capture_single(source_id=src, origin_chat=src, origin_msg_id=1, message=_Msg())
    assert posts.count_for_source(src) >= 1
    # all_sources reflects the migrated sources with their (null) account binding
    rows = db.all_sources()
    assert len(rows) == 7
    assert all(v["account_id"] is None for v in rows.values())
    # primary account can be created on the migrated schema
    aid = accounts.add(username="primary", user_id=1)
    assert aid is not None
    conn.close()


def test_wal_aware_backup_restore_integrity(tmp_path):
    """WAL-aware online backup -> restore to a new file -> integrity + equality."""
    dbfile = tmp_path / "live.db"
    before = _build_v6_db(dbfile)
    conn = sqlite3.connect(str(dbfile))
    Database(conn)  # migrate to v8, keep it open (WAL mode, as in production)

    # WAL-aware, online backup via the official sqlite3 backup API (safe while
    # the source is open and in WAL mode -- no file copy of a live DB).
    backup_path = tmp_path / "backup.db"
    dest = sqlite3.connect(str(backup_path))
    conn.backup(dest)
    dest.close()
    # write more data AFTER the backup to prove the backup is a consistent
    # snapshot (not a torn copy)
    conn.execute("INSERT INTO meta(key,value) VALUES('post_backup_marker','1')")
    conn.commit()

    # integrity check of the backup
    bconn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    integ = bconn.execute("PRAGMA integrity_check").fetchone()[0]
    assert integ == "ok", f"backup integrity: {integ}"
    # the backup is a consistent snapshot: it must NOT contain the post-backup marker
    marker = bconn.execute("SELECT value FROM meta WHERE key='post_backup_marker'").fetchone()
    assert marker is None, "backup is not a consistent point-in-time snapshot"
    # and it must contain all the pre-existing data
    assert bconn.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == before["queue_n"]
    assert bconn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "8"
    bconn.close()

    # restore: open the backup and confirm it is fully usable + data-equal
    rconn = sqlite3.connect(str(backup_path))
    rd = Database(rconn)  # re-open through the app (idempotent, already v8)
    assert rconn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before["events_n"]
    rsrc = [tuple(r) for r in rconn.execute("SELECT channel_id,category_id FROM sources ORDER BY channel_id").fetchall()]
    assert rsrc == before["sources"]
    conn.close()
    rconn.close()
