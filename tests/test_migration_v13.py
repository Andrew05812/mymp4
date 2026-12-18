"""3.13.0 — v12 -> v13 migration: strict superset, lossless.

Adds (additive only, no destructive operations):
  * posts.caption_explicit INTEGER NOT NULL DEFAULT 0
      — the operator edited the caption explicitly; the auto-send path must
        use the post's caption as-is (0 = legacy rule rendering, unchanged).
  * source_accounts(channel_id, account_id, first_seen)
      — which account captured which source channel (FR-11).
  * forwarded(dest_chat, dest_topic, source_id, origin_msg_id, mode,
              delivered_msg_id, ts) UNIQUE(dest, source, mode)
      — manual-forward ledger: duplicate protection + delivery history
        (FR-09.3).

Rollback: the 3.12.0 code ignores every v13 object (deploy old code on the
v13 schema) or restore the pre-3.13.0 backup.
"""
from __future__ import annotations

import sqlite3

from app.core.db import CURRENT_VERSION, Database
from app.core.events import EventLog
from app.core.posts import PostStore
from app.core.queue import Queue


class _M:
    def __init__(self, mid, text="", photo=None, document=None):
        self.id = mid
        self.text = text
        self.photo = photo
        self.video = None
        self.gif = False
        self.video_note = None
        self.document = document
        self.animation = None
        self.grouped_id = None


def test_v12_to_v13_lossless(tmp_path):
    path = str(tmp_path / "db.sqlite3")
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)          # fresh DB: created at CURRENT_VERSION
    posts = PostStore(conn)

    p1 = posts.capture_single(source_id=10, origin_chat=-100,
                              origin_msg_id=500, message=_M(500, text="hello"))
    p2 = posts.capture_album(source_id=10, origin_chat=-100, grouped_id=99,
                             messages=[_M(501, photo=1), _M(502, photo=1)])
    db.create_category("C", topic_id=7, min_seconds=0)
    q = Queue(conn, eventlog=EventLog(conn))
    q.enqueue(10, 500)
    db.mark_sent(10, 500)

    # ---- simulate the pre-3.13.0 state (schema v12) ----
    conn.execute("UPDATE meta SET value='12' WHERE key='schema_version'")
    # The 3.12.0 code did not know these columns: drop them entirely so the
    # migration has to (re)create AND backfill them — exactly the production
    # path (rows captured by 3.12.0 have no caption_original at all).
    conn.execute("ALTER TABLE posts DROP COLUMN caption_explicit")
    conn.execute("ALTER TABLE posts DROP COLUMN caption_original")
    conn.commit()
    conn.close()

    conn2 = sqlite3.connect(path, check_same_thread=False)
    conn2.row_factory = sqlite3.Row
    db2 = Database(conn2)        # runs the v12 -> v13 migration
    ver = int(conn2.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
    assert ver == CURRENT_VERSION and ver >= 13  # v13 objects, may chain higher

    # new objects exist
    pcols = {r[1] for r in conn2.execute("PRAGMA table_info(posts)")}
    assert "caption_explicit" in pcols
    tables = {r[0] for r in conn2.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"source_accounts", "forwarded"} <= tables
    fcols = {r[1] for r in conn2.execute("PRAGMA table_info(forwarded)")}
    assert {"dest_chat", "dest_topic", "source_id", "origin_msg_id",
            "mode", "delivered_msg_id", "ts"} <= fcols

    # all v12 data preserved (row counts + content on pre-existing columns)
    assert conn2.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 2
    assert conn2.execute(
        "SELECT caption FROM posts WHERE id=?", (p1.id,)).fetchone()[0] == "hello"
    assert conn2.execute(
        "SELECT COUNT(*) FROM post_items WHERE post_id=?",
        (p2.id,)).fetchone()[0] == 2
    assert conn2.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 1
    assert conn2.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 1
    assert db2.is_sent(10, 500) is True
    # the new column defaults to the legacy behaviour
    assert conn2.execute(
        "SELECT caption_explicit FROM posts WHERE id=?",
        (p1.id,)).fetchone()[0] == 0
    # caption_original backfilled from the capture-time caption for legacy
    # rows (the v12 file had no such column at all)
    assert conn2.execute(
        "SELECT caption_original FROM posts WHERE id=?",
        (p1.id,)).fetchone()[0] == "hello"

    # idempotency + FK health: reopening changes nothing
    conn2.close()
    conn3 = sqlite3.connect(path, check_same_thread=False)
    conn3.row_factory = sqlite3.Row
    db3 = Database(conn3)
    assert int(conn3.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]) == CURRENT_VERSION
    assert conn3.execute("PRAGMA foreign_key_check").fetchall() == []
    conn3.close()


# ---------------------------------------------------------------- ledger API


def test_forwarded_ledger_roundtrip(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "d.sqlite3"), check_same_thread=False)
    db = Database(conn)
    conn.row_factory = sqlite3.Row

    assert db.forwarded_exists(-2001, None, 10, 500, "original") is None
    assert db.record_forwarded(-2001, None, 10, 500, "original", 777) is True
    row = db.forwarded_exists(-2001, 0, 10, 500, "original")
    assert row is not None and row["delivered_msg_id"] == 777

    # different topic / mode / chat are distinct destinations
    assert db.forwarded_exists(-2001, 5, 10, 500, "original") is None
    assert db.forwarded_exists(-2002, 0, 10, 500, "original") is None
    assert db.forwarded_exists(-2001, 0, 10, 500, "custom") is None

    # re-recording the same destination updates in place (still one row)
    assert db.record_forwarded(-2001, None, 10, 500, "original", 888) is True
    rows = conn.execute(
        "SELECT * FROM forwarded WHERE dest_chat=-2001").fetchall()
    assert len(rows) == 1 and rows[0]["delivered_msg_id"] == 888

    items = db.list_forwarded(10, 500)
    assert len(items) == 1 and items[0]["dest_chat"] == -2001
    assert db.list_forwarded(10, 999) == []
    conn.close()
