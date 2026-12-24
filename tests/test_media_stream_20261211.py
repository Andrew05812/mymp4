"""2026-12-11 — media pipeline fix regression tests.

Covers the production defect where ``media_cache`` called
``Telethon.download_media(<bare file_id str>)``. Telethon resolves such
strings as *bot* file ids only, silently returns ``None`` WITHOUT writing
anything, and the API answered 404 "media not downloadable" for every post
(all 359 — videos AND photos). The fix resolves the source Message first
(``get_messages`` -> ``download_media(msg)``) and maps honest failures to
HTTP: 410 (source deleted at Telegram), 502 (fetch failed now), 404
(degenerate item). Also covered here: atomic cache writes, Range/206
streaming, content-type sniffing (animations are MP4, never image/png),
short-lived streaming tickets for native ``<video>`` playback, the frame
branch, background frame generation and the real ``regenerate-frame`` path.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core import auth as authmod
from app.core import frames as framesmod
from app.core import media_cache
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue

BOT = "TEST:BOT"
OWNER = 123
TICKET_KEY = hmac.new(b"unit-test-key", b"domain-separation", hashlib.sha256).digest()

# Magic-byte-correct payloads: MP4 (ftyp at offset 4) and JPEG.
MP4 = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 2
JPEG = b"\xff\xd8\xff\xe0" + b"JPEGDATA" * 32 + b"\xff\xd9"


def init_data_for(bot_token: str = BOT, owner: int = OWNER, uid: int | None = None) -> str:
    uid = OWNER if uid is None else uid
    data = {"user": json.dumps({"id": uid, "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H(uid: int | None = None) -> dict:
    return {"X-Init-Data": init_data_for(uid=uid)}


class FakeMediaClient:
    """Minimal Telethon surface for media tests: get_messages + download_media.

    ``download_media`` writes ``payload`` to the requested file -- mimicking
    the REAL contract (Message object in, bytes out). ``silent_noop``
    reproduces the old production bug shape: the client returns without
    writing anything and without raising.
    """

    class _Msg:
        def __init__(self, mid):
            self.id = mid
            self.media = object()

    def __init__(self, payload: bytes = MP4):
        self.payload = payload
        self.downloads = 0
        self.msg_exists = True
        self.download_raises: Exception | None = None
        self.silent_noop = False

    async def get_messages(self, chat, ids=None, limit=None):
        if not self.msg_exists:
            return []
        ids = list(ids) if ids else []
        return [self._Msg(i) for i in ids]

    async def get_message(self, chat, msg_id):
        return self._Msg(msg_id) if self.msg_exists else None

    async def download_media(self, target, file=None, **kw):
        self.downloads += 1
        if self.download_raises is not None:
            raise self.download_raises
        if self.silent_noop:
            return None  # old bug shape: no write, no error
        if file:
            with open(file, "wb") as fh:
                fh.write(self.payload)
        return file


class _FrameRes:
    def __init__(self, path, at):
        self.path = Path(path)
        self.at_seconds = at


def _make_env(tmp_path, *, ticket_key=TICKET_KEY, auth_required=False,
              payload=MP4):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    tg = FakeMediaClient(payload=payload)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    from app.api import build_app
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=auth_required,
                    media_ticket_key=ticket_key)
    return {"conn": conn, "db": db, "posts": posts, "access": access,
            "tg": tg, "client": TestClient(app), "app": app,
                      "tmp": tmp_path}


@pytest.fixture
def env(tmp_path):
    e = _make_env(tmp_path)
    yield e
    e["conn"].close()


@pytest.fixture
def env_nokey(tmp_path):
    """Same app but WITHOUT a media-ticket key (feature off -> 503 on issue)."""
    e = _make_env(tmp_path, ticket_key=None)
    yield e
    e["conn"].close()


def _seed(posts, kind="video", msg_id=7001, source_id=100, chat=-1000):
    class Media:
        id = f"fid-{msg_id}"
        size = 1024

    class M:
        video = Media() if kind == "video" else None
        photo = Media() if kind == "photo" else None
        gif = False
        video_note = None
        document = None
        animation = None
        text = ""

    return posts.capture_single(source_id=source_id, origin_chat=chat,
                                origin_msg_id=msg_id, message=M())


# ---------------------------------------------------------------- media_cache
def test_cache_source_gone_raises():
    tg = FakeMediaClient()
    tg.msg_exists = False
    with pytest.raises(media_cache.SourceGone):
        asyncio.run(media_cache.get_or_download(
            tg, "fid", "/tmp/mc-unused-1", key="k-gone", media_type="video",
            origin_chat=-1000, origin_msg_id=41509))


def test_cache_download_exception_raises_failed(tmp_path):
    tg = FakeMediaClient()
    tg.download_raises = RuntimeError("proxy down")
    with pytest.raises(media_cache.DownloadFailed):
        asyncio.run(media_cache.get_or_download(
            tg, "fid", tmp_path, key="k-raise", media_type="video",
            origin_chat=-1000, origin_msg_id=7))
    assert not list(tmp_path.glob("*.part"))  # no partial files left behind


def test_cache_silent_noop_raises_failed_and_logs(tmp_path, caplog):
    """The exact 2026-12-11 production bug shape: the client returns without
    writing anything. The new contract must NOT swallow it silently."""
    tg = FakeMediaClient()
    tg.silent_noop = True
    cache_dir = tmp_path / "cache"  # dedicated dir: conftest adds its own dirs
    import logging
    with caplog.at_level(logging.WARNING):
        with pytest.raises(media_cache.DownloadFailed):
            asyncio.run(media_cache.get_or_download(
                tg, "fid", cache_dir, key="k-silent", media_type="video",
                origin_chat=-1000, origin_msg_id=7))
    assert any("produced no file" in r.message for r in caplog.records)
    assert not list(cache_dir.glob("*"))  # nothing cached, nothing partial


def test_cache_success_atomic_and_hit(tmp_path):
    tg = FakeMediaClient()
    p1 = asyncio.run(media_cache.get_or_download(
        tg, "fid", tmp_path, key="42-1", media_type="video",
        origin_chat=-1000, origin_msg_id=7))
    assert p1 is not None and p1.read_bytes() == MP4
    assert tg.downloads == 1
    assert not list(tmp_path.glob("*.part"))  # atomic publish, no leftovers
    p2 = asyncio.run(media_cache.get_or_download(
        tg, "fid", tmp_path, key="42-1", media_type="video",
        origin_chat=-1000, origin_msg_id=7))
    assert p2 == p1 and tg.downloads == 1  # cache hit: no re-download


def test_cache_fallback_to_file_id_without_origin(tmp_path):
    tg = FakeMediaClient()
    p = asyncio.run(media_cache.get_or_download(
        tg, "fid-str", tmp_path, key="k3", media_type="photo"))
    assert p is not None and p.suffix == ".jpg" and p.read_bytes() == MP4


def test_cache_concurrent_same_key_single_download(tmp_path):
    tg = FakeMediaClient()

    async def one():
        return await media_cache.get_or_download(
            tg, "fid", tmp_path, key="9-1", media_type="video",
            origin_chat=-1000, origin_msg_id=3)

    async def both():
        return await asyncio.gather(one(), one())

    r1, r2 = asyncio.run(both())
    assert r1 == r2 and tg.downloads == 1


# ------------------------------------------------------------------- media API
def test_media_serves_real_bytes_sniffs_type(env):
    p = _seed(env["posts"])
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200
    assert r.content == MP4
    # ftyp magic -> video/mp4 (the OLD map answered octet-stream for videos
    # without a frame and image/png for animations).
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers.get("accept-ranges") == "bytes"


def test_media_range_206(env):
    p = _seed(env["posts"])
    url = f"/api/posts/{p.id}/media?pos=1"
    r = env["client"].get(url, headers={**H(), "Range": "bytes=4-11"})
    assert r.status_code == 206
    assert r.content == MP4[4:12]
    assert r.headers["content-range"].startswith("bytes 4-11/")


def test_media_photo_content_type(env):
    p = _seed(env["posts"], kind="photo")
    env["tg"].payload = JPEG
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"


def test_media_deleted_source_is_410(env):
    p = _seed(env["posts"])
    env["tg"].msg_exists = False
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 410
    assert "deleted" in r.json()["detail"]


def test_media_fetch_failure_is_502(env):
    p = _seed(env["posts"])
    env["tg"].download_raises = RuntimeError("proxy down")
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 502


def test_media_silent_noop_is_502_not_silent_404(env):
    p = _seed(env["posts"])
    env["tg"].silent_noop = True
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 502  # honest error -- never the old silent 404


def test_media_requires_auth(env):
    p = _seed(env["posts"])
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1")
    assert r.status_code == 401
    r2 = env["client"].get(f"/api/posts/{p.id}/media?pos=1",
                           headers={"X-Init-Data": "garbage"})
    assert r2.status_code == 401


def test_media_gated_403_without_grant(tmp_path):
    """AUTH_REQUIRED on + no access grant -> even valid initData is refused."""
    e = _make_env(tmp_path, auth_required=True)
    try:
        p = _seed(e["posts"], msg_id=7100)
        r = e["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
        assert r.status_code == 403
    finally:
        e["conn"].close()


def test_multi_item_positions(env):
    """Album-style post: each item position resolves and downloads separately."""
    posts, conn = env["posts"], env["conn"]
    p = _seed(posts, kind="photo", msg_id=7200)
    conn.execute(
        "INSERT INTO post_items (post_id,pos,origin_msg_id,media_type,file_ref,"
        "file_id,file_name,file_size) VALUES (?,?,?,?,'',?,?,?)",
        (p.id, 2, 7201, "photo", "fid-7201", "b.jpg", 10))
    conn.commit()
    env["tg"].payload = JPEG
    r1 = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    r2 = env["client"].get(f"/api/posts/{p.id}/media?pos=2", headers=H())
    assert r1.status_code == 200 and r2.status_code == 200
    assert env["tg"].downloads == 2


# ---------------------------------------------------------------------- ticket
def test_ticket_flow(env):
    p = _seed(env["posts"])
    c = env["client"]
    t = c.post(f"/api/posts/{p.id}/media-ticket?pos=1", headers=H())
    assert t.status_code == 200
    j = t.json()
    assert j["exp"] > int(time.time()) and len(j["ticket"]) == 32
    # The ticket ALONE (no X-Init-Data) unlocks exactly this (post, pos).
    r = c.get(f"/api/posts/{p.id}/media?pos=1&exp={j['exp']}&ticket={j['ticket']}")
    assert r.status_code == 200 and r.content == MP4
    # Tampered ticket -> 401.
    r2 = c.get(f"/api/posts/{p.id}/media?pos=1&exp={j['exp']}&ticket={'0' * 32}")
    assert r2.status_code == 401
    # A ticket for one position does not unlock another -> 401.
    r3 = c.get(f"/api/posts/{p.id}/media?pos=2&exp={j['exp']}&ticket={j['ticket']}")
    assert r3.status_code == 401
    # Issuance itself requires the full auth gate.
    assert c.post(f"/api/posts/{p.id}/media-ticket?pos=1").status_code == 401


def test_ticket_expiry(monkeypatch, env):
    p = _seed(env["posts"])
    c = env["client"]
    j = c.post(f"/api/posts/{p.id}/media-ticket?pos=1", headers=H()).json()
    import app.api.ops as opsmod
    real_time = time.time
    # Fast-forward past the TTL: the signed ticket must then be refused.
    monkeypatch.setattr(opsmod.time, "time", lambda: real_time() + 100_000)
    r = c.get(f"/api/posts/{p.id}/media?pos=1&exp={j['exp']}&ticket={j['ticket']}")
    assert r.status_code == 401


def test_ticket_endpoint_without_key_is_503(env_nokey):
    p = _seed(env_nokey["posts"])
    c = env_nokey["client"]
    assert c.post(f"/api/posts/{p.id}/media-ticket?pos=1").status_code == 401
    assert c.post(f"/api/posts/{p.id}/media-ticket?pos=1",
                  headers=H()).status_code == 503
    # initData-only media still works while tickets are off (compat).
    r = c.get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200


# ----------------------------------------------------------------------- frames
def test_frame_no_longer_replaces_video_media(env, tmp_path):
    """3.12.0: the 3.11.x 'frame JPEG instead of the video' shortcut is gone.
    /media always returns the REAL file bytes (a <video> pointed at a JPEG
    cannot play); the generated frame is a card asset served by /thumb."""
    posts = env["posts"]
    p = _seed(posts)
    frame = tmp_path / "frames" / f"frame-{p.id}.jpg"
    frame.write_bytes(JPEG)
    posts.set_frame(p.id, str(frame), source="auto")
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4"  # the video, not the frame
    assert env["tg"].downloads == 1  # real media was fetched (legacy path)
    # ...while the CARD thumbnail still serves the generated frame JPEG.
    t = env["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
    assert t.status_code == 200
    assert t.headers["content-type"] == "image/jpeg"
    assert t.content == JPEG


def test_regenerate_frame_real_path(env, monkeypatch):
    posts = env["posts"]
    p = _seed(posts)

    def fake_regen(video_path, *, out_dir, post_id, duration=None,
                   ffmpeg=None, rng=None, at_seconds=None,
                   avoid_seconds=None):  # 3.15.6 kwargs
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(JPEG)
        return _FrameRes(out, 1.5)

    monkeypatch.setattr(framesmod, "regenerate_frame", fake_regen)
    # 3.15.5: regeneration is async — a context-managed client keeps the
    # event loop alive so the background task can finish, then poll.
    from fastapi.testclient import TestClient
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
        assert r.status_code == 200 and r.json()["ok"] is True
        st = {"state": "idle"}
        for _ in range(400):
            st = c.get(
                f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
    assert posts.get(p.id).frame_path is not None
    assert env["tg"].downloads == 1  # the video was downloaded first


def test_regenerate_frame_deleted_source(env, monkeypatch):
    posts = env["posts"]
    p = _seed(posts)
    env["tg"].msg_exists = False

    def boom(*a, **k):  # pragma: no cover - must never run
        raise AssertionError("ffmpeg must not run for a deleted source")

    monkeypatch.setattr(framesmod, "regenerate_frame", boom)
    # 3.15.5: async — the honest 502 detail now lands in /frame-status.
    from fastapi.testclient import TestClient
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
        st = {"state": "idle"}
        for _ in range(400):
            st = c.get(
                f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
    assert st["state"] == "error", st
    assert "deleted" in (st.get("detail") or "")


def test_background_frame_after_first_video(env, monkeypatch):
    """First access to a single video schedules ffmpeg frame generation in
    the background (3.12.0: the generator fetches the full file through the
    bounded cache itself, since media are streamed). /media keeps serving
    the real video; the frame appears on /thumb afterwards."""
    posts = env["posts"]
    p = _seed(posts)
    calls = []

    def fake_regen(video_path, *, out_dir, post_id, duration=None,
                   ffmpeg=None, rng=None, at_seconds=None,
                   avoid_seconds=None):  # 3.15.6 kwargs
        calls.append(post_id)
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(JPEG)
        return _FrameRes(out, 2.0)

    monkeypatch.setattr(framesmod, "regenerate_frame", fake_regen)
    env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    deadline = time.time() + 5
    while time.time() < deadline and posts.get(p.id).frame_path is None:
        time.sleep(0.05)
    assert calls == [p.id]
    assert posts.get(p.id).frame_path is not None
    # /media STILL serves the real video (never the frame JPEG)...
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4"
    assert r.content == MP4
    # ...and the generated frame now serves the card thumbnail.
    t = env["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
    assert t.status_code == 200
    assert t.headers["content-type"] == "image/jpeg"
    assert t.content == JPEG


# ------------------------------------------------------------------ content types
def test_sniff_media_type(tmp_path):
    import app.api.ops as opsmod
    cases = [
        (b"\x00\x00\x00\x20ftypisom", "video/mp4"),
        (JPEG, "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, "image/png"),
        (b"GIF89a" + b"\x00" * 10, "image/gif"),
        (b"\x1aE\xdf\xa3" + b"\x00" * 10, "video/webm"),
        (b"%PDF-1.4", "application/pdf"),
        (b"\x00\x01\x02\x03", None),
    ]
    for blob, want in cases:
        f = tmp_path / "x.bin"
        f.write_bytes(blob)
        assert opsmod._sniff_media_type(f) == want


def test_fallback_media_type():
    import app.api.ops as opsmod
    # The 2026-12-11 fix: Telegram animations are H.264 MP4, never image/png.
    assert opsmod._fallback_media_type("animation") == "video/mp4"
    assert opsmod._fallback_media_type("video") == "video/mp4"
    assert opsmod._fallback_media_type("photo") == "image/jpeg"
    assert opsmod._fallback_media_type("document") == "application/octet-stream"