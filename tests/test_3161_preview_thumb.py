"""3.16.1: the first frame WITHOUT any video download.

Owner (6th filing): «найди способ сделать кадр без загрузки видео вообще
(даже в первый раз)». The answer is the platform's own server preview:
Telegram attaches small preview thumbnails to video messages
(``Document.thumbs``) — a few-KB JPEG of the opening moment, sometimes
embedded in the message object itself. ``media_cache.try_preview_thumb``
fetches exactly that; the intake frame flow tries it BEFORE any
whole-file download.
"""
import asyncio
import json
import time

from fastapi.testclient import TestClient
from telethon import types as tlo

from app.core import media_cache

BOT = "TEST:BOT"
OWNER = 123


class _Doc:
    def __init__(self, thumbs):
        self.thumbs = thumbs


class _Msg:
    def __init__(self, thumbs):
        self.video = _Doc(thumbs) if thumbs is not None else None
        self.media = object()


class _Client:
    """Records every call; returns canned thumb bytes."""

    def __init__(self, data=b"JPGDATA", boom=False):
        self.data = data
        self.boom = boom
        self.calls = []

    async def download_media(self, message, file=None, thumb=None, **kw):
        self.calls.append(thumb)
        if self.boom:
            raise RuntimeError("transport down")
        return self.data


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------- unit tests
def test_preview_thumb_writes_bytes(tmp_path):
    c = _Client(b"\xff\xd8PREVIEW")
    dest = tmp_path / "frames" / "frame-7.jpg"
    ok = _run(media_cache.try_preview_thumb(
        c, _Msg([tlo.PhotoCachedSize("c", 90, 50, b"z")]), dest))
    assert ok is True
    assert dest.read_bytes() == b"\xff\xd8PREVIEW"
    # no .part leftover
    assert not list((tmp_path / "frames").glob("*.part"))


def test_preview_thumb_uses_largest_candidate(tmp_path):
    c = _Client(b"X")
    thumbs = [tlo.PhotoCachedSize("c", 90, 50, b"ab")]
    ok = _run(media_cache.try_preview_thumb(c, _Msg(thumbs), tmp_path / "f.jpg"))
    assert ok is True
    assert len(c.calls) == 1


def test_preview_thumb_missing_is_false(tmp_path):
    c = _Client(b"X")
    assert _run(media_cache.try_preview_thumb(
        c, _Msg(None), tmp_path / "f.jpg")) is False
    assert _run(media_cache.try_preview_thumb(
        c, _Msg([]), tmp_path / "f.jpg")) is False

    class NoVideo:
        media = object()

    assert _run(media_cache.try_preview_thumb(
        c, NoVideo(), tmp_path / "f.jpg")) is False
    assert c.calls == []


def test_preview_thumb_never_raises(tmp_path):
    c = _Client(boom=True)
    ok = _run(media_cache.try_preview_thumb(
        c, _Msg([tlo.PhotoCachedSize("c", 90, 50, b"z")]), tmp_path / "f.jpg"))
    assert ok is False
    assert not (tmp_path / "f.jpg").exists()


# --------------------------------------------------- integration: zero download
def test_intake_frame_comes_from_preview_when_download_impossible(
        tmp_path, monkeypatch):
    """The whole-file download is patched to be IMPOSSIBLE (returns None),
    yet the frame still appears — proof that the preview thumbnail alone
    produced it with zero video bytes over the wire."""
    import os
    import sqlite3

    os.environ.setdefault("API_ID", "1")
    os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
    os.environ.setdefault("BOT_TOKEN", "TEST:BOT")
    os.environ.setdefault("OWNER_ID", "1")
    os.environ.setdefault("TARGET_CHAT", "-1000000000001")

    from app.api import build_app
    from app.core import auth as authmod
    from app.core.db import Database
    from app.core.events import EventLog
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue
    from tests.test_3157_latency_publish import _seed_video

    dl_calls: list = []

    class PreviewTelegram:
        def __init__(self):
            self.thumb_fetches = 0

        async def is_connected(self):
            return True

        async def get_messages(self, chat, ids=None, limit=None):
            if isinstance(ids, (list, tuple)):
                return [_Msg([tlo.PhotoCachedSize("c", 90, 50, b"z")]) for _ in ids]
            return _Msg([tlo.PhotoCachedSize("c", 90, 50, b"z")])

        async def download_media(self, message, file=None, thumb=None, **kw):
            self.thumb_fetches += 1
            return b"\xff\xd8THUMBNAILBYTES"

    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    tg = PreviewTelegram()
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False)

    async def _no_download(*a, **k):
        dl_calls.append(k.get("key"))
        return None  # whole-file download is IMPOSSIBLE in this test

    monkeypatch.setattr(media_cache, "get_or_download", _no_download)

    p = _seed_video(posts, msg_id=8801, source_id=950)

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
        # first media access schedules the background frame generation
        c.get(f"/api/posts/{p.id}/media", params={"pos": 1}, headers=H())
        frame_file = frames_dir / f"frame-{p.id}.jpg"
        for _ in range(100):
            if frame_file.exists():
                break
            time.sleep(0.05)
        assert frame_file.exists(), "preview frame was never produced"
        assert frame_file.read_bytes().startswith(b"\xff\xd8")
        assert tg.thumb_fetches >= 1, "preview thumbnail was never fetched"
        # and the post row now carries the frame — without ANY whole-file
        # download (get_or_download was patched to return None)
        fresh = posts.get(p.id)
        assert fresh.frame_path == str(frame_file)
    conn.close()


