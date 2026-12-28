"""3.16.2: PARTIAL frame regeneration — the player's own technique.

Owner (repeated filing): «может в тг можно не грузить всё видео, а брать
только один кадр (например как при перемотке)». Prod-verified 27.12:
``upload.getFile(location, offset, limit)`` IS a real MTProto range
fetch and ffmpeg extracts a frame from a file PREFIX alone (8 MB prefix
of a 208 MB video -> valid frame). These tests pin the planner, the
assembler and the regen wiring.
"""
import asyncio
import time
import json

from fastapi.testclient import TestClient

from app.core import frames, media_cache

BOT = "TEST:BOT"
OWNER = 123


class _Bytes:
    def __init__(self, b):
        self.bytes = b


class _FakeRangeClient:
    """Serves upload.getFile ranges over a virtual file of `total` bytes."""

    def __init__(self, total):
        self.total = total
        self.offsets = []
        self._sender = object()

    async def _call(self, sender, req):
        off, lim = req.offset, req.limit
        self.offsets.append(off)
        if off >= self.total:
            return _Bytes(b"")
        return _Bytes(b"x" * min(lim, self.total - off))


class _Doc:
    def __init__(self, size, duration=None):
        self.id = 1
        self.access_hash = 2
        self.file_reference = b"ref"
        self.size = size
        attrs = []
        if duration is not None:
            class A:
                pass
            a = A()
            a.duration = duration
            attrs.append(a)
        self.attributes = attrs


# ------------------------------------------------------------- prefix_plan
def test_prefix_plan_skips_tiny_and_unknown():
    assert frames.prefix_plan(0, 100.0) is None
    assert frames.prefix_plan(50 * 1024 * 1024, None) is None
    assert frames.prefix_plan(50 * 1024 * 1024, 0) is None
    # small files: whole download is cheaper and feeds the pool build
    assert frames.prefix_plan(4 * 1024 * 1024, 60.0) is None
    assert frames.prefix_plan(15 * 1024 * 1024, 60.0) is None


def test_prefix_plan_auto_and_pinned():
    # 200 MB clip: auto moment -> prefix far below the whole file
    plan = frames.prefix_plan(200 * 1024 * 1024, 600.0)
    assert plan is not None
    want, at = plan
    assert want < 20 * 1024 * 1024, want
    assert 0 < at <= 600.0
    # pinned early moment -> prefix covers up to that moment (+margin)
    want2, at2 = frames.prefix_plan(200 * 1024 * 1024, 600.0, 30.0)
    assert want2 is not None and at2 == 30.0
    assert want2 < 60 * 1024 * 1024
    # pinned LATE moment -> prefix would cover ~everything: no benefit
    assert frames.prefix_plan(200 * 1024 * 1024, 600.0, 570.0) is None


# ----------------------------------------------------------- fetch_prefix
def test_fetch_prefix_assembles_and_stops_at_eof():
    total = 3 * 1024 * 1024 + 500 * 1024
    c = _FakeRangeClient(total)
    out = asyncio.run(media_cache.fetch_prefix(c, _Doc(total), 10 * 1024 * 1024))
    assert out is not None
    assert len(out) == total
    # first wave starts at 0 with aligned 1MB offsets; extra in-flight
    # offsets of the wave are harmless
    assert c.offsets[:4] == [0, 1048576, 2097152, 3145728]


def test_fetch_prefix_exact_file():
    total = 2 * 1024 * 1024
    c = _FakeRangeClient(total)
    out = asyncio.run(media_cache.fetch_prefix(c, _Doc(total), total))
    assert len(out) == total


def test_fetch_prefix_graceful_without_support():
    class NoRange:
        pass
    assert asyncio.run(
        media_cache.fetch_prefix(NoRange(), _Doc(10 << 20), 4 << 20)) is None


# ------------------------------------------- regen wiring: prefix beats download
def test_regen_uses_prefix_without_full_download(tmp_path, monkeypatch):
    import os
    import sqlite3

    os.environ.setdefault("API_ID", "1")
    os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
    os.environ.setdefault("BOT_TOKEN", "TEST:BOT")
    os.environ.setdefault("OWNER_ID", "1")
    os.environ.setdefault("TARGET_CHAT", "-1000000000001")

    from app.core.db import Database
    from app.core.events import EventLog
    from app.core.queue import Queue
    from app.core.posts import PostStore
    from app.core.password_auth import Access
    from app.core import auth as authmod
    from app.api import build_app

    from tests.test_3157_latency_publish import _seed_video, _make_env

    env = _make_env(tmp_path)
    posts, app, tg = env["posts"], env["app"], env["tg"]

    # the source message now carries a real-looking video document
    class VMsg:
        def __init__(self):
            self.media = object()
            self.video = _Doc(200 * 1024 * 1024, duration=600.0)

    orig_get = tg.get_messages

    async def _gm(chat, ids=None, limit=None):
        if isinstance(ids, (list, tuple)) and ids:
            return [VMsg() for _ in ids]
        return VMsg()

    monkeypatch.setattr(tg, "get_messages", _gm)

    downloads = []

    async def _rec_download(*a, **k):
        downloads.append(k.get("key"))
        return None  # whole-file download stays impossible -> honest 502

    monkeypatch.setattr(media_cache, "get_or_download", _rec_download)

    async def _fake_prefix(client, document, length, **kw):
        return b"P" * (1 << 20)  # 1 MB prefix is enough for the wiring

    monkeypatch.setattr(media_cache, "fetch_prefix", _fake_prefix)

    extracted = []

    def _fake_extract(video_path, *, out_dir, post_id, at_seconds, **kw):
        extracted.append((video_path, at_seconds))
        from pathlib import Path as _P
        final = _P(out_dir) / f"frame-{post_id}.jpg"
        final.write_bytes(b"\xff\xd8X")
        return frames.FrameResult(path=str(final), width=0, height=0,
                                  at_seconds=at_seconds)

    monkeypatch.setattr(frames, "extract_frame", _fake_extract)

    p = _seed_video(posts, msg_id=77001, source_id=951)

    def H() -> dict:
        import hashlib
        import hmac
        from urllib.parse import urlencode
        data = {"user": json.dumps({"id": OWNER, "first_name": "T"}),
                "auth_date": str(int(time.time()))}
        secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return {"X-Init-Data": urlencode(data)}

    with TestClient(app) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        # 3.19.0: regeneration is a BACKGROUND task (3.15.5 contract) — the
        # old instant assertions raced it (the two CI flakes on «prefix file
        # was not cleaned»). Wait for the honest terminal state first.
        st = {"state": "idle"}
        for _ in range(200):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st.get("state") == "done", st
        assert extracted, "prefix extraction never ran"
        # the temp prefix file is removed after extraction
        leftovers = [pth for pth in downloads]  # downloads must stay empty
        assert not downloads, "whole-file download attempted despite prefix"
        prefix_tmp = (tmp_path / "media-cache" / f"{p.id}-prefix.mp4")
        assert not prefix_tmp.exists(), "temp prefix file was not cleaned"
    env["conn"].close()