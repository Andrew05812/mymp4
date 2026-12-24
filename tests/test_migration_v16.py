"""Schema v16 (posts.meta_json, FR-06) — additive migration integrity.

Proven: the migration is idempotent, keeps the DB internally consistent
(PRAGMA integrity_check + foreign_key_check), and rows captured before the
column existed still load honestly (meta=None) instead of exploding.
"""
from __future__ import annotations

import sqlite3

from app.core.db import CURRENT_VERSION, Database


def _fresh(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "mig.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    Database(conn)
    return conn


def test_v16_is_current_and_consistent(tmp_path):
    conn = _fresh(tmp_path)
    # The version only ever GROWS (additive steps); the invariant under test
    # is that a fresh DB carries the whole migration chain through v16.
    assert CURRENT_VERSION >= 16
    v = conn.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert v == str(CURRENT_VERSION)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
    assert "meta_json" in cols


def test_migration_idempotent_and_integrity(tmp_path):
    conn = _fresh(tmp_path)
    Database(conn)  # re-run on an already-current DB
    Database(conn)  # twice more — nothing may drift
    v = conn.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert v == str(CURRENT_VERSION)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_pre_v16_rows_load_honestly(tmp_path):
    """A row without meta_json (captured before v16) must NOT raise — the
    store reports meta=None and every consumer falls back to 'unknown'."""
    conn = _fresh(tmp_path)
    Database(conn)
    # emulate a pre-v16 row: NULL the blob + verify the raw row still reads
    conn.execute(
        """INSERT INTO posts (source_id, account_id, origin_chat, origin_msg_id,
                              kind, media_type, caption, caption_mode,
                              frame_source, ts)
           VALUES (9, NULL, 9, 77, 'single', 'video', 'old', 'keep', 'none', 1.0)""")
    conn.commit()
    from app.core.posts import PostStore
    p = PostStore(conn).get_by_origin(9, 77)
    assert p is not None and p.meta is None
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_capture_then_integrity(tmp_path):
    """After real captures the DB stays consistent (FKs, items order)."""
    conn = _fresh(tmp_path)
    Database(conn)
    from app.core.posts import PostStore

    class _F:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class _M:
        id = 5
        text = "x"
        video = _F(duration=60, size=10, w=640, h=360, file_name="a.mp4",
                   mime_type="video/mp4")
        photo = None
        document = None
        gif = False
        video_note = None
        animation = None
        grouped_id = None

    store = PostStore(conn)
    store.capture_single(source_id=1001, origin_chat=1001, origin_msg_id=5,
                         message=_M())
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    p = store.get_by_origin(1001, 5)
    assert p.meta and p.meta["anchor"]["duration"] == 60