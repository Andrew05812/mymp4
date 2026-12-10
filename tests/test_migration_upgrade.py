"""3.7.3 -> 3.7.5 — production upgrade path: v6 -> v9 migration + WAL backup/restore.

The GMKtec production DB is on **schema v6** (3.5.8) with real data
(7 sources, ~552 queue, ~1744 events, ~512 sent, plus the settings/audit/pause
tables). Upgrading to the current code runs the v7 + v8 + v9 migrations (content
layer + media metadata + allow-list), all additive.

3.7.5 strengthens this to cover **every** pre-migration user table (not just the
5 hot ones) and to compare **every pre-existing column** of **every pre-existing
row**, byte for byte — proving the migration is lossless and never alters or
drops existing data.

Proven:
  1. schema_version=<current>, every new table/column exists;
  2. FULL content comparison across ALL user tables + pre-existing columns;
  3. ``PRAGMA foreign_key_check`` clean (no orphans introduced by migration);
  4. **idempotency** — re-opening the migrated DB changes nothing;
  5. the migrated DB is functional through real code paths;
  6. a WAL-aware online backup restores to a consistent, data-equal, FK-clean file.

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


# ---------------------------------------------------------------------------
# v6 database synthesis (faithful 3.5.8-era schema + production-scale data)
# ---------------------------------------------------------------------------
def _user_tables(conn) -> list:
    """Every user table (excludes sqlite_* bookkeeping)."""
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _cols(conn, table) -> list:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def _colmap(conn) -> dict:
    """{table: [columns]} for every user table, captured at a point in time."""
    return {t: _cols(conn, t) for t in _user_tables(conn)}


def _snapshot(conn, colmap: dict) -> dict:
    """Full row-by-row snapshot of every table, using its PRE-migration columns
    (so the comparison is width-stable even where a migration adds columns).
    The single ``schema_version`` meta row is excluded — it is the migration's
    own bookkeeping and is expected to change."""
    snap = {}
    for t, cols in colmap.items():
        cols_sql = ", ".join('"%s"' % c for c in cols)
        rows = conn.execute(f'SELECT {cols_sql} FROM "{t}" ORDER BY rowid').fetchall()
        if t == "meta":
            rows = [r for r in rows if r[0] != "schema_version"]
        snap[t] = [tuple(r) for r in rows]
    return snap


def _build_v6_db(path) -> tuple:
    """Build a faithful 3.5.8-era (schema v6) DB with production-scale, varied
    data across ALL user tables. Returns (colmap, before_snapshot)."""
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
    conn.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')")

    # ---- realistic, VARIED data (mirrors the production scale) ------------
    now = time.time()
    conn.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (1,'Кино',11,30)")
    conn.execute("INSERT INTO categories(id,name,topic_id,min_seconds) VALUES (2,'Новости',21,30)")
    src_ids = [-100100 - i for i in range(7)]
    for i, cid in enumerate(src_ids):
        conn.execute("INSERT INTO sources(channel_id,category_id) VALUES (?,?)",
                     (cid, 1 if i % 2 == 0 else 2))
    for i in range(512):
        conn.execute("INSERT OR IGNORE INTO sent(chat_id,msg_id) VALUES (?,?)",
                     (src_ids[i % 7], 900000 + i))
    # varied queue states (a real production DB has all of these)
    states = ["pending", "processing", "completed", "failed", "archived",
              "awaiting_confirmation"]
    for i in range(552):
        cid = src_ids[i % 7]
        st = states[i % len(states)]
        conn.execute(
            "INSERT INTO queue(source_id,tg_msg_id,media_type,detected_at,enqueued_at,"
            "status,destination,idempotency,operation_id,delivered_msg_id) VALUES"
            " (?,?,?,?,?,?,?,?,?,?)",
            (cid, 800000 + i, "video", now - 1000 + i, now - 999 + i, st,
             1001, f"q-{i}",
             f"op-{i}" if st in ("completed", "processing") else None,
             500000 + i if st == "completed" else None))
    for i in range(1744):
        conn.execute(
            "INSERT INTO events(ts,etype,source_id,tg_msg_id,status) VALUES (?,?,?,?,?)",
            (now - 5000 + i, "video.enqueued" if i % 2 else "video.forwarded",
             src_ids[i % 7], 700000 + i, "ok"))

    # ---- the remaining v6 tables (settings / pause / audit / archived) ----
    for i, cid in enumerate(src_ids[:3]):
        conn.execute(
            "INSERT INTO source_settings(source_id,allow_video,allow_video_note,"
            "allow_animation,allow_photo,allow_document,allow_album,min_duration,"
            "max_duration,include_keywords,exclude_keywords,keyword_mode,"
            "caption_mode,caption_template,inherit_rules) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, 1, 0, 1, 0, 0, 1, 5, 600, "trailer,official",
             "ad", "any", "keep", None, 1 if i % 2 else 0))
    for cid in (1, 2):
        conn.execute(
            "INSERT INTO category_settings(category_id,allow_video,allow_video_note,"
            "allow_animation,allow_photo,allow_document,allow_album,min_duration,"
            "max_duration,include_keywords,exclude_keywords,keyword_mode,"
            "caption_mode,caption_template,inherit_rules) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, 1, 0, 0, 1, 0, 1, 0, None, "promo", "news", "any",
             "keep", None, 1))
    for k, v in [("notify_enabled", "1"), ("notify_interval", "3600"),
                 ("theme", "dark"), ("last_full_sync", str(int(now - 3600)))]:
        conn.execute("INSERT INTO settings(key,value) VALUES (?,?)", (k, v))
    conn.execute(
        "INSERT INTO source_pause(source_id,paused_at,resume_at,reason) VALUES (?,?,?,?)",
        (src_ids[5], now - 1800, None, "manual"))
    for i, act in enumerate(("source.pause", "queue.retry")):
        conn.execute(
            "INSERT INTO admin_audit(ts,action,target,user_id,detail) VALUES (?,?,?,?,?)",
            (now - 3600 + i, act, str(src_ids[i]), 99, f"detail-{i}"))
    conn.execute("INSERT INTO archived(channel_id,archived_at) VALUES (?,?)",
                 (src_ids[6], int(now - 7200)))
    conn.commit()

    colmap = _colmap(conn)
    before = _snapshot(conn, colmap)
    conn.close()
    return colmap, before


# ---------------------------------------------------------------------------
# Upgrade path: v6 -> v9
# ---------------------------------------------------------------------------
def test_v6_to_v9_upgrade_preserves_all_data(tmp_path):
    dbfile = tmp_path / "prod_v6.db"
    colmap, before = _build_v6_db(dbfile)

    # Every v6 user table must be present in the synthesized baseline.
    for t in ("categories", "sources", "sent", "meta", "archived", "events",
              "queue", "source_settings", "category_settings", "settings",
              "source_pause", "admin_audit"):
        assert t in colmap, f"v6 baseline missing table {t}"

    conn = sqlite3.connect(str(dbfile))
    db = Database(conn)  # runs v7 + v8 + v9

    # 1) version bumped to current
    assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(dbmod.CURRENT_VERSION)

    # 2) all new content-layer + allow-list tables exist
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("posts", "post_items", "access", "access_attempts", "accounts",
              "allowed_users"):
        assert t in tables, f"table {t} missing after migration"

    # 3) new columns present (v7 on queue/sources, v8 on post_items/accounts)
    def cols(t):
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')}
    assert {"account_id", "post_id", "deleted_at"} <= cols("queue")
    assert "account_id" in cols("sources")
    assert {"file_id", "file_name", "file_size"} <= cols("post_items")
    assert {"is_primary", "last_error", "last_connected"} <= cols("accounts")

    # 4) FULL content preservation: EVERY table, EVERY pre-existing column,
    #    every row identical (schema_version row excluded as bookkeeping).
    after = _snapshot(conn, colmap)
    for table in colmap:
        assert after[table] == before[table], (
            f"table {table}: {len(before[table])} pre-existing rows, "
            f"migration altered/dropped data "
            f"(after {len(after[table])})")

    # 5) FK integrity is clean after the migration (no orphans introduced)
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    assert fk == [], f"foreign key violations after migration: {fk[:5]}"

    # 6) IDEMPOTENCY: re-opening the migrated DB is a no-op (safe to restart)
    v9_snapshot = _snapshot(conn, colmap)
    conn2 = sqlite3.connect(str(dbfile))
    Database(conn2)  # re-run migrations on an already-current DB
    assert conn2.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(dbmod.CURRENT_VERSION)
    assert _snapshot(conn2, colmap) == v9_snapshot, "re-opening the migrated DB changed data"
    conn2.close()

    # 7) the migrated DB is FUNCTIONAL (real code paths work on it)
    posts = PostStore(conn)
    accounts = AccountStore(conn)
    src = after["sources"][0][0]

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
    rows = db.all_sources()
    assert len(rows) == 7
    assert all(v["account_id"] is None for v in rows.values())
    aid = accounts.add(username="primary", user_id=1)
    assert aid is not None
    conn.close()


def test_wal_aware_backup_restore_integrity(tmp_path):
    """WAL-aware online backup -> restore to a new file -> integrity + equality + FK."""
    dbfile = tmp_path / "live.db"
    colmap, before = _build_v6_db(dbfile)
    conn = sqlite3.connect(str(dbfile))
    Database(conn)  # migrate to v9, keep it open (WAL mode, as in production)

    # WAL-aware online backup via the official sqlite3 backup API (safe while the
    # source is open and in WAL mode -- no file copy of a live DB).
    backup_path = tmp_path / "backup.db"
    dest = sqlite3.connect(str(backup_path))
    conn.backup(dest)
    dest.close()
    # write more data AFTER the backup to prove the backup is a consistent snapshot
    conn.execute("INSERT INTO meta(key,value) VALUES('post_backup_marker','1')")
    conn.commit()

    bconn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # consistent point-in-time snapshot: NOT the post-backup write...
    assert bconn.execute("SELECT value FROM meta WHERE key='post_backup_marker'").fetchone() is None
    # ...all pre-existing data present and intact across EVERY table...
    bsnap = _snapshot(bconn, colmap)
    for table in colmap:
        assert bsnap[table] == before[table], f"backup lost/changed {table} data"
    # ...and FK-clean
    assert bconn.execute("PRAGMA foreign_key_check").fetchall() == []
    bconn.close()

    # restore: open the backup through the app (idempotent, already v9) and confirm
    # it is fully usable + data-equal
    rconn = sqlite3.connect(str(backup_path))
    Database(rconn)  # re-open through the app (idempotent, already v9)
    rsnap = _snapshot(rconn, colmap)
    for table in colmap:
        assert rsnap[table] == before[table], f"restored {table} differs from original"
    assert rconn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(dbmod.CURRENT_VERSION)
    conn.close()
    rconn.close()
