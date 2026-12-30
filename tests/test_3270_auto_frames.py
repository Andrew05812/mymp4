"""3.27.0 — auto frame backfill + force caption sweep + locate-by-link."""
from __future__ import annotations

import datetime
import json
import sqlite3
import types

import pytest
from fastapi.testclient import TestClient

from tests.test_3157_latency_publish import BOT, OWNER, H, FakeTelegram


@pytest.fixture
def env(tmp_path):
    """Same self-contained construction as test_3170's env (CI-proven)."""
    from app.api import build_app
    from app.core import auth as authmod
    from app.core import db as dbmod
    from app.core import events as evmod
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = dbmod.Database(conn)
    el = evmod.EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    tg = FakeTelegram()
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False)
    yield {"conn": conn, "db": db, "posts": posts, "queue": queue,
           "tg": tg, "app": app, "frames_dir": frames_dir}
    conn.close()


def _seed_post(conn, *, post_id=1, source_id=-1001234567890, msg_id=4242,
               grouped=None, media_type="video", frame_path=None,
               frame_source="none", ts=1798660000.0):
    conn.execute(
        "INSERT INTO posts (id, source_id, account_id, origin_chat, "
        "origin_msg_id, grouped_id, kind, media_type, caption, "
        "caption_mode, frame_path, frame_source, ts) "
        "VALUES (?, ?, 1, ?, ?, ?, 'video', ?, '', 'keep', ?, ?, ?)",
        (post_id, source_id, source_id, msg_id, grouped, media_type,
         frame_path, frame_source, ts))
    conn.commit()


def test_pick_pending_selection(env):
    from app.core import frame_backfill as fb
    conn = env["conn"]
    _seed_post(conn, post_id=1)                                   # candidate
    _seed_post(conn, post_id=2, msg_id=43, grouped=777)            # album member
    _seed_post(conn, post_id=3, msg_id=44, frame_path="/x/f.jpg")  # has frame
    _seed_post(conn, post_id=4, msg_id=45,
               frame_source=fb._THUMB_MARK)                        # skipped
    _seed_post(conn, post_id=5, msg_id=46, media_type="photo")     # not video
    conn.execute("INSERT INTO post_items (post_id, pos, origin_msg_id, "
                 "media_type) VALUES (1, 1, 4242, 'video')")       # single: 1 item
    conn.commit()
    ids = [r["id"] for r in fb.pick_pending(conn, limit=10)]
    assert ids == [1]  # one stored item = a SINGLE video (prod shape)
    conn.execute("INSERT INTO post_items (post_id, pos, origin_msg_id, "
                 "media_type) VALUES (1, 2, 4243, 'video')")       # -> album
    conn.commit()
    ids = [r["id"] for r in fb.pick_pending(conn, limit=10)]
    assert ids == []  # 2+ items = album -> the owner's skip case


def test_auto_frame_extracts_from_prefix(env, tmp_path, monkeypatch):
    import asyncio
    from app.core import frame_backfill as fb
    conn = env["conn"]
    _seed_post(conn, post_id=9)
    post = conn.execute("SELECT * FROM posts WHERE id=9").fetchone()

    class Doc:
        id = 555
        access_hash = 1
        file_reference = b"\x01"
        size = 200 * 1024 * 1024
        thumbs = None

        class _A:
            duration = 900
        attributes = [_A()]

    class Msg:
        video = Doc()

    async def _resolve(client, chat, msg_id):
        return Msg()

    async def _prefix(client, doc, length, **kw):
        return b"\x00" * length

    monkeypatch.setattr("app.core.media_cache._resolve_message", _resolve)
    monkeypatch.setattr("app.core.media_cache.fetch_prefix", _prefix)

    calls = {}

    def _extract(video_path, *, out_dir, post_id, at_seconds, **kw):
        calls["at"] = at_seconds
        calls["exists"] = True
        out = env["frames_dir"] / f"frame-{post_id}.jpg"
        out.write_bytes(b"jpg")
        return types.SimpleNamespace(path=str(out))

    monkeypatch.setattr("app.core.frames.extract_frame", _extract)

    loop = asyncio.new_event_loop()
    try:
        r = loop.run_until_complete(
            fb.auto_frame_for_post(env["tg"], conn, post,
                                   env["frames_dir"], tmp_path / "mc"))
    finally:
        loop.close()
    assert r == "auto"
    row = conn.execute("SELECT frame_path, frame_source FROM posts "
                       "WHERE id=9").fetchone()
    assert row["frame_path"].endswith("frame-9.jpg")
    assert row["frame_source"] == "auto"
    assert calls["exists"] is True
    # the prefix cache file is the SAME per-post key the ops regen uses
    assert (tmp_path / "mc" / "frame-9.bin").is_file()


def test_auto_frame_adopts_pool_and_skips_no_size(tmp_path):
    import asyncio
    from app.core import frame_backfill as fb
    conn = env_conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    from app.core import db as dbmod
    # reuse the real schema through the app's Database wrapper
    conn.close()
    import tempfile, pathlib
    d = pathlib.Path(tempfile.mkdtemp())
    conn = sqlite3.connect(str(d / "t.db"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    Database = dbmod.Database
    Database(conn)  # creates the schema
    _seed_post(conn, post_id=11)
    _seed_post(conn, post_id=12, msg_id=43)
    pool = tmp_path / "frame-11-p0.jpg"
    pool.write_bytes(b"x")
    assert fb.adopt_pool(conn, tmp_path, 11) is True
    row = conn.execute("SELECT frame_path FROM posts WHERE id=11").fetchone()
    assert row["frame_path"].endswith("frame-11-p0.jpg")

    class DocNoSize:
        size = 0
        thumbs = [object()]  # VideoSize placeholders: NOT a skip reason now

    class Msg2:
        video = DocNoSize()

    async def _resolve(client, chat, msg_id):
        return Msg2()

    import unittest.mock as m
    with m.patch("app.core.media_cache._resolve_message", _resolve):
        post = conn.execute("SELECT * FROM posts WHERE id=12").fetchone()
        loop = asyncio.new_event_loop()
        try:
            r = loop.run_until_complete(
                fb.auto_frame_for_post(None, conn, post,
                                       tmp_path, d / "mc"))
        finally:
            loop.close()
    assert r == "skipped:no-size"  # thumbs placeholders no longer short-circuit
    row = conn.execute("SELECT frame_source FROM posts "
                       "WHERE id=12").fetchone()
    assert row["frame_source"] == fb._SKIP_MARK


def test_chat_sweep_edits_every_media_message_missing_template(env, monkeypatch):
    """3.27.1 CHAT-TRUTH: the destination scan edits every media message
    whose caption differs from the configured template — album siblings,
    empty captions and ancient deliveries included."""
    database, tg = env["db"], env["tg"]
    database.conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) VALUES('rule.caption_mode','replace')")
    database.conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) VALUES('rule.caption_template','TPL-CAPTION')")
    database.conn.commit()

    class M:
        def __init__(s, i, text, media=True):
            s.id = i
            s.text = text
            s.media = object() if media else None

    msgs = [M(10, 'original caption'), M(11, '', media=False),
            M(12, 'TPL-CAPTION'), M(13, '')]

    async def _iter(chat, limit=None, max_id=0, **kw):
        for m in msgs:
            if not int(max_id) or int(m.id) < int(max_id):
                yield m

    async def _gm(*a, **kw):
        return []

    edits = []

    async def _edit(chat, msg_id, text=None, parse_mode=None, **kw):
        edits.append((msg_id, text))

    monkeypatch.setattr(tg, "iter_messages", _iter, raising=False)
    monkeypatch.setattr(tg, "edit_message", _edit, raising=False)
    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/repair-captions-chat", headers=H(),
                   json={"max_edits": 50, "scan_limit": 100, "max_id": 0})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["scanned"] == 4
        assert d["edited"] == 2          # 10 (original) + 13 (empty)
        assert d["failed"] == 0
    assert [e[0] for e in edits] == [10, 13]
    assert all(e[1] for e in edits)      # the template caption went out


def test_chat_sweep_pagination_min_id(env, monkeypatch):
    database, tg = env["db"], env["tg"]
    database.conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) VALUES('rule.caption_mode','replace')")
    database.conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) VALUES('rule.caption_template','TPL')")
    database.conn.commit()

    class M:
        def __init__(s, i):
            s.id = i
            s.text = 'x'
            s.media = object()

    seen = []

    async def _iter(chat, limit=None, max_id=0, **kw):
        n = 0
        for i in (5, 4, 3, 2, 1):
            if not int(max_id) or i < int(max_id):
                if limit and n >= int(limit):
                    return
                n += 1
                yield M(i)

    async def _edit(chat, msg_id, text=None, parse_mode=None, **kw):
        seen.append(msg_id)

    monkeypatch.setattr(tg, "iter_messages", _iter, raising=False)
    monkeypatch.setattr(tg, "edit_message", _edit, raising=False)
    with TestClient(env["app"]) as c:
        # scan_limit caps the window: 2 of {3,2,1} per call, cursor descends
        r = c.post("/api/queue/repair-captions-chat", headers=H(),
                   json={"max_edits": 50, "scan_limit": 2, "max_id": 4})
        assert r.json()["next_max_id"] == 2   # lowest id of this window
        r2 = c.post("/api/queue/repair-captions-chat", headers=H(),
                    json={"max_edits": 50, "scan_limit": 2, "max_id": 2})
        assert r2.json()["next_max_id"] == 1  # continues downward


def test_backfill_run_once_parallel(env, monkeypatch):
    import asyncio
    from app.core import frame_backfill as fb
    conn = env["conn"]
    _seed_post(conn, post_id=21)
    _seed_post(conn, post_id=22, msg_id=44)
    _seed_post(conn, post_id=23, msg_id=45)
    done = []

    async def _fake(client, c2, post, frame_dir, cache_dir):
        done.append(int(post["id"]))
        return "auto"

    monkeypatch.setattr(fb, "auto_frame_for_post", _fake)
    loop = asyncio.new_event_loop()
    try:
        res = loop.run_until_complete(
            fb.run_once(None, conn, env["frames_dir"], batch=10,
                        concurrency=4))
    finally:
        loop.close()
    assert sorted(res) == ["auto", "auto", "auto"]
    assert sorted(done) == [21, 22, 23]


def test_force_caption_sweep_and_locate_by_link(env, monkeypatch):
    from tests.test_3157_latency_publish import _seed_video
    posts, database, tg, queue = (env["posts"], env["db"], env["tg"],
                                  env["queue"])
    p = _seed_video(posts, msg_id=88101)
    queue.enqueue(source_id=p.source_id, tg_msg_id=p.origin_msg_id,
                  media_type="video")
    row = database.conn.execute(
        "SELECT id FROM queue WHERE tg_msg_id=?", (p.origin_msg_id,)).fetchone()
    tid = int(row["id"])
    database.conn.execute(
        "UPDATE queue SET status='succeeded', completed_at=1798662200.0, "
        "delivered_msg_id=77001, delivered_msg_ids='[77001]' WHERE id=?",
        (tid,))
    database.conn.commit()

    edits = []

    async def _edit(chat, msg_id, text=None, parse_mode=None, **kw):
        edits.append((msg_id, text))

    monkeypatch.setattr(tg, "edit_message", _edit)

    with TestClient(env["app"]) as c:
        # locate by the DESTINATION link (t.me/c form) and by the raw number
        r1 = c.get("/api/posts?q=" + "https://t.me/c/1234567890/77001",
                   headers=H())
        assert r1.status_code == 200
        ids1 = [x["id"] for x in r1.json()["posts"]]
        r2 = c.get("/api/posts?q=77001", headers=H())
        ids2 = [x["id"] for x in r2.json()["posts"]]
        assert ids1 == ids2 == [p.id]
        # force sweep edits the ALREADY-delivered post
        r3 = c.post("/api/queue/repair-captions", headers=H(),
                    json={"since_ts": 0, "limit": 10, "force": True})
        assert r3.status_code == 200, r3.text
        d = r3.json()
        assert d["checked"] == 1 and d["repaired"] == 1
        assert d["after_id"] == tid
    assert edits and edits[0][0] == 77001


def test_force_caption_not_modified_counts_ok(env, monkeypatch):
    from tests.test_3157_latency_publish import _seed_video
    posts, database, tg, queue = (env["posts"], env["db"], env["tg"],
                                  env["queue"])
    p = _seed_video(posts, msg_id=88102)
    queue.enqueue(source_id=p.source_id, tg_msg_id=p.origin_msg_id,
                  media_type="video")
    row = database.conn.execute(
        "SELECT id FROM queue WHERE tg_msg_id=?", (p.origin_msg_id,)).fetchone()
    tid = int(row["id"])
    database.conn.execute(
        "UPDATE queue SET status='succeeded', completed_at=1798662300.0, "
        "delivered_msg_id=77002, delivered_msg_ids='[77002]' WHERE id=?",
        (tid,))
    database.conn.commit()

    async def _edit(chat, msg_id, text=None, parse_mode=None, **kw):
        raise RuntimeError(
            "Content of the message was not modified (EditMessageRequest)")

    monkeypatch.setattr(tg, "edit_message", _edit)
    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/repair-captions", headers=H(),
                   json={"since_ts": 0, "limit": 10, "force": True})
        assert r.status_code == 200
        d = r.json()
        assert d["repaired"] == 1
        assert d["items"][0].get("unchanged") is True