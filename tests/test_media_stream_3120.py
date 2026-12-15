"""3.12.0 — true HTTP Range streaming of ORIGINAL Telegram media.

The 3.11.x contract was: every media request => FULL ``download_media`` into
the local media-cache => first byte after the complete Telegram download
(measured on production: 6.29 MB cold video -> 40.6 s TTFB). The 3.12.0
contract under test here:

* ``GET /api/posts/{id}/media`` for video/animation/document streams the
  requested Range through Telethon ``iter_download`` -- EXACTLY the requested
  slice is fetched, NOTHING is written to the media-cache, first byte after
  one 512 KB chunk;
* the Range matrix (200 / 206 / 416 / suffix / multi / malformed) is correct;
* the iterator is closed whenever the consumer stops (no leaked Telegram
  transfer);
* photos keep the 3.11.1 bounded full-download path byte-identically;
* the "JPEG frame instead of video" shortcut is gone;
* tickets are still required and repeated Range requests within the TTL are
  accepted (one ticket per video, not per Range).

The fake client counts every requested slice, so "no full download" is
asserted on the transport boundary, not assumed.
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
from app.core import media_stream
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue

BOT = "TEST:BOT"
OWNER = 123
TICKET_KEY = hmac.new(b"unit-test-key", b"domain-separation",
                      hashlib.sha256).digest()

# A deterministic 1.5 MB payload: 206-range math is exact and readable.
N = 1536 * 1024
PAYLOAD = bytes((i * 7 + 3) % 256 for i in range(N))


def init_data_for(uid: int | None = None) -> str:
    uid = OWNER if uid is None else uid
    data = {"user": json.dumps({"id": uid, "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H(uid: int | None = None) -> dict:
    return {"X-Init-Data": init_data_for(uid=uid)}


class FakeStreamClient:
    """Telethon stand-in with BOTH surfaces: legacy ``download_media`` (the
    photo/fallback path) and 3.12.0 ``iter_download`` (the streaming path).
    Every requested slice is recorded so tests can prove the server fetched
    ONLY what the Range asked for."""

    class _Msg:
        def __init__(self, mid, size):
            self.id = mid
            self.input_chat = -1000
            class _M:
                pass
            m = _M()
            m.size = size
            self.media = m

    def __init__(self, payload: bytes = PAYLOAD):
        self.payload = payload
        self.downloads = 0
        self.resolve_count = 0
        self.msg_exists = True
        self.resolve_raises: Exception | None = None
        self.stream_calls: list[tuple[int, int | None]] = []
        self.stream_closed = 0
        self.stream_error: Exception | None = None

    async def get_messages(self, chat, ids=None, limit=None):
        self.resolve_count += 1
        if self.resolve_raises is not None:
            raise self.resolve_raises
        if not self.msg_exists:
            return []
        ids = list(ids) if ids else []
        return [self._Msg(i, len(self.payload)) for i in ids]

    async def download_media(self, target, file=None, **kw):
        self.downloads += 1
        if file:
            with open(file, "wb") as fh:
                fh.write(self.payload)
        return file

    def iter_download(self, msg, *, offset=0, limit=None, chunk_size=None,
                      request_size=None, file_size=None, dc_id=None, **kw):
        self.stream_calls.append((int(offset), limit))
        n = len(self.payload)
        chunk = int(chunk_size or 512 * 1024)

        class _It:
            def __init__(s):
                s._pos = 0

            def __aiter__(s):
                return s

            async def __anext__(s):
                if s._pos == 0 and self.stream_error is not None:
                    raise self.stream_error
                if limit is not None and s._pos >= int(limit):
                    raise StopAsyncIteration
                start = offset + s._pos * chunk
                end = min(n, offset + (s._pos + 1) * chunk)
                if offset >= n or end <= offset:
                    raise StopAsyncIteration
                s._pos += 1
                # SEQUENTIAL slice — real Telethon yields the NEXT <=chunk
                # bytes of the file, never a cumulative prefix. (The 3.12.0
                # fixture returned payload[offset:end] prefixes; a full-range
                # response then re-sent the first chunk's bytes and no test
                # caught it because exact-content checks never spanned >1
                # chunk. Found by the 3.14.0 streaming-reliability audit.)
                return self.payload[start:end]

            def close(s):
                self.stream_closed += 1

        return _It()


def _make_env(tmp_path, payload=PAYLOAD):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    tg = FakeStreamClient(payload=payload)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    from app.api import build_app
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, media_ticket_key=TICKET_KEY)
    return {"conn": conn, "db": db, "posts": posts, "access": access,
            "tg": tg, "client": TestClient(app), "tmp": tmp_path,
            "cache_dir": frames_dir.parent / "media-cache"}


@pytest.fixture
def env(tmp_path):
    e = _make_env(tmp_path)
    yield e
    e["conn"].close()


class _Media:
    def __init__(self, id_="fid", size=None, name=None):
        self.id = id_
        self.size = size or 1024
        self.file_name = name


class _M:
    def __init__(self, text="", video=None, photo=None, document=None,
                 animation=None):
        self.text = text or None
        self.video = video
        self.photo = photo
        self.document = document
        self.animation = animation
        self.gif = False
        self.video_note = None


def _seed(env, kind="video", msg_id=9001, name=None, source_id=100):
    posts = env["posts"]
    kw = {kind: _Media(id_=f"fid-{msg_id}",
                       size=len(env["tg"].payload), name=name)}
    m = _M(**kw)
    p = posts.capture_single(source_id=source_id, origin_chat=-1000,
                             origin_msg_id=msg_id, message=m, account_id=1)
    env["conn"].commit()
    return p


def _ticket(env, post_id, pos=1) -> str:
    r = env["client"].post(f"/api/posts/{post_id}/media-ticket?pos={pos}",
                           headers=H())
    assert r.status_code == 200, r.text
    b = r.json()
    return f"exp={b['exp']}&ticket={b['ticket']}"


def _media(env, post_id, pos=1, range_: str | None = None, ticket=True,
           method="GET"):
    url = f"/api/posts/{post_id}/media?pos={pos}"
    if ticket:
        url += "&" + _ticket(env, post_id, pos)
    headers = {} if ticket else H()
    if range_ is not None:
        headers["Range"] = range_
    if method == "HEAD":
        return env["client"].head(url, headers=headers)
    return env["client"].get(url, headers=headers)


def _with_frame(env, p):
    """Pre-set a frame so the 3.11.x background frame generator (a deliberate
    bounded full download, NOT the playback path) does not run while these
    tests assert that PLAYBACK fetches nothing from the legacy surface."""
    frame = env["tmp"] / "frames" / f"frame-{p.id}.jpg"
    frame.write_bytes(b"\xff\xd8\xff\xe0" + b"FRAME" * 32)
    env["posts"].set_frame(p.id, str(frame), source="auto")
    env["conn"].commit()
    return frame


# ------------------------------------------------------------------ parse_range (unit)
def test_parse_range_matrix():
    P = media_stream.parse_range
    assert P(None, 1000) is None
    assert P("", 1000) is None
    assert P("bytes=0-499", 1000) == (0, 499)
    assert P("bytes=500-", 1000) == (500, 999)
    assert P("BYTES=10-20", 1000) == (10, 20)
    assert P("bytes= -10 ", 1000) == (990, 999)
    assert P("bytes=-1000", 1000) == (0, 999)
    assert P("bytes=-2000", 1000) == (0, 999)      # clamp, not an error
    assert P("bytes=0-999999", 1000) == (0, 999)   # clamp
    assert P("bytes=0-9,100-19", 1000) == (0, 9)   # first of a multi-range
    # malformed -> ignore (serve whole), per RFC 7233 3.1:
    assert P("bytes=abc", 1000) is None
    assert P("bytes=", 1000) is None
    assert P("bytes=-", 1000) is None
    assert P("bytes=1-2-3", 1000) is None
    assert P("items=0-9", 1000) is None
    with pytest.raises(media_stream.RangeNotSatisfiable):
        P("bytes=-0", 1000)
    with pytest.raises(media_stream.RangeNotSatisfiable):
        P("bytes=1000-", 1000)
    with pytest.raises(media_stream.RangeNotSatisfiable):
        P("bytes=10-5", 1000)
    with pytest.raises(media_stream.RangeNotSatisfiable):
        P("bytes=5-", 0)  # empty representation, any first byte unsatisfiable


# ------------------------------------------------------------------ basic streaming
def test_stream_200_full_no_range(env):
    p = _seed(env)
    _with_frame(env, p)   # suppress the background frame generator
    r = _media(env, p.id)
    assert r.status_code == 200
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-length"] == str(N)
    assert "content-range" not in r.headers
    assert r.headers["content-type"] == "video/mp4"
    assert r.content == PAYLOAD
    # NO full download, NO cache file: the transport saw only the streaming
    # surface.
    assert env["tg"].downloads == 0
    assert not env["cache_dir"].exists() or not any(env["cache_dir"].iterdir())


def test_stream_206_exact_bytes(env):
    p = _seed(env)
    for rng, sl in [("bytes=0-99", PAYLOAD[0:100]),
                    ("bytes=100-199", PAYLOAD[100:200]),
                    ("bytes=1000-1999", PAYLOAD[1000:2000]),
                    ("bytes=0-9", PAYLOAD[0:10]),
                    ("bytes=5-", PAYLOAD[5:]),
                    (f"bytes={N - 50}-{N - 1}", PAYLOAD[-50:]),
                    ("bytes=-25", PAYLOAD[-25:])]:
        r = _media(env, p.id, range_=rng)
        assert r.status_code == 206, rng
        start_s, end_s = rng.split("=")[1].split("-")
        if start_s == "":
            s, e = N - int(end_s), N - 1
        else:
            s = int(start_s)
            e = int(end_s) if end_s else N - 1
        assert r.headers["content-range"] == f"bytes {s}-{e}/{N}", rng
        assert r.headers["content-length"] == str(e - s + 1), rng
        assert r.content == sl, rng


def test_stream_beyond_eof_clamped(env):
    p = _seed(env)
    r = _media(env, p.id, range_="bytes=0-999999999")
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-{N - 1}/{N}"
    assert len(r.content) == N


def test_stream_416(env):
    p = _seed(env)
    for rng in (f"bytes={N}-", "bytes=10-5"):
        r = _media(env, p.id, range_=rng)
        assert r.status_code == 416, rng
        assert r.headers["content-range"] == f"bytes */{N}", rng
        assert r.content == b""


def test_stream_head_no_body_no_fetch(env):
    p = _seed(env)
    r = _media(env, p.id, range_="bytes=0-99", method="HEAD")
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-99/{N}"
    assert r.headers["content-length"] == "100"
    r2 = _media(env, p.id, method="HEAD")
    assert r2.status_code == 200
    assert r2.headers["content-length"] == str(N)
    assert env["tg"].stream_calls == []  # HEAD fetches NOTHING from Telegram


def test_stream_only_requested_slice_fetched(env):
    """The core 3.12.0 guarantee: a mid-file Range fetches ONLY that slice
    (no leading bytes, no full file)."""
    p = _seed(env)
    _with_frame(env, p)
    off, size = 100000, 300000
    r = _media(env, p.id, range_=f"bytes={off}-{off + size - 1}")
    assert r.status_code == 206
    assert r.content == PAYLOAD[off:off + size]
    assert env["tg"].stream_calls == [(off, (size + 512 * 1024 - 1) // (512 * 1024))]
    assert env["tg"].downloads == 0


def test_stream_several_ranges_one_ticket(env):
    """A player fires several Range requests (2 MB seeks) with the SAME
    ticket: every one must be accepted within the TTL."""
    p = _seed(env)
    _with_frame(env, p)
    tk = _ticket(env, p.id)
    url = f"/api/posts/{p.id}/media?pos=1&{tk}"
    for rng in ("bytes=0-99", "bytes=0-99", f"bytes={N // 2}-{N // 2 + 99}"):
        r = env["client"].get(url, headers={"Range": rng})
        assert r.status_code == 206
    # message resolve is cached (one get_messages, not one per Range)
    assert env["tg"].resolve_count == 1


def test_stream_ticket_required_and_expires(env):
    p = _seed(env)
    # no ticket, no initData -> 401
    r = env["client"].get(f"/api/posts/{p.id}/media?pos=1")
    assert r.status_code == 401
    # expired ticket -> 401 (renewal required)
    r2 = env["client"].get(
        f"/api/posts/{p.id}/media?pos=1&exp={int(time.time()) - 5}&ticket=x")
    assert r2.status_code == 401


# ------------------------------------------------------------------ no full download / no cache
def test_stream_never_writes_media_cache(env):
    p = _seed(env)
    _with_frame(env, p)
    for rng in ("bytes=0-999", "bytes=900000-901000", None):
        _media(env, p.id, range_=rng)
    assert env["tg"].downloads == 0
    if env["cache_dir"].exists():
        assert [x for x in env["cache_dir"].iterdir()
                if x.name != ".lru" and not x.name.endswith(".part")] == []


def test_stream_multiple_videos_isolated(env):
    p1 = _seed(env, msg_id=9001)
    p2 = _seed(env, msg_id=9002)
    _with_frame(env, p1)
    _with_frame(env, p2)
    r1 = _media(env, p1.id, range_="bytes=0-99")
    r2 = _media(env, p2.id, range_="bytes=0-99")
    assert r1.content == PAYLOAD[0:100]
    assert r2.content == PAYLOAD[0:100]
    assert env["tg"].stream_calls[0][0] == 0
    assert env["tg"].stream_calls[1][0] == 0


# ------------------------------------------------------------------ cancellation
def test_stream_closes_iterator_when_consumer_stops(env):
    """Emulating a closed player: the generator is abandoned after the first
    chunk -- the Telethon iterator MUST be closed (no leaked DC sender)."""
    tg = env["tg"]
    msg = tg._Msg(1, len(PAYLOAD))

    async def consume():
        it = media_stream.telegram_range_stream(tg, msg, start=0, end=N - 1,
                                                file_size=N, log_id="test")
        got = 0
        async for chunk in it:
            got += len(chunk)
            if got >= 512 * 1024:
                break   # consumer stops (client disconnected)
        return got

    got = asyncio.run(consume())
    assert got == 512 * 1024
    assert tg.stream_closed == 1          # iterator closed exactly once
    assert len(tg.stream_calls) == 1
    # only the first chunk was ever requested from "Telegram"
    assert tg.stream_calls[0] == (0, N // (512 * 1024))


def test_stream_error_mid_stream_closes_iterator(env):
    tg = env["tg"]
    tg.stream_error = OSError("network reset mid-stream")
    msg = tg._Msg(1, len(PAYLOAD))

    async def consume():
        it = media_stream.telegram_range_stream(tg, msg, start=0, end=99999,
                                                file_size=N, log_id="test")
        got = 0
        with pytest.raises(OSError):
            async for chunk in it:
                got += len(chunk)
        return got

    asyncio.run(consume())
    assert tg.stream_closed == 1


# ------------------------------------------------------------------ typed failures
def test_stream_source_gone_410(env):
    p = _seed(env)
    env["tg"].msg_exists = False
    r = _media(env, p.id, range_="bytes=0-99")
    assert r.status_code == 410


def test_stream_resolve_failed_502(env):
    p = _seed(env)
    env["tg"].resolve_raises = RuntimeError("proxy down")
    r = _media(env, p.id, range_="bytes=0-99")
    assert r.status_code == 502


def test_stream_missing_file_id_404(env):
    posts = env["posts"]
    m = _M(text="no media")
    p = posts.capture_single(source_id=100, origin_chat=-1000,
                             origin_msg_id=9100, message=m, account_id=1)
    env["conn"].commit()
    r = _media(env, p.id)
    assert r.status_code == 404


# ------------------------------------------------------------------ mime + media types
def test_stream_mime_by_file_name(env):
    cases = [("clip.MP4", "video/mp4"), ("clip.webm", "video/webm"),
             ("clip.mkv", "video/x-matroska"), ("a.PDF", "application/pdf")]
    for i, (name, want) in enumerate(cases):
        d = env["tmp"] / f"mime{i}"
        d.mkdir(parents=True, exist_ok=True)
        e2 = _make_env(d)
        p = _seed(e2, kind="document", msg_id=9200 + i, name=name)
        r = _media(e2, p.id, range_="bytes=0-9")
        assert r.status_code == 206
        assert r.headers["content-type"] == want, name
        e2["conn"].close()


def test_document_is_streamed_not_downloaded(env):
    p = _seed(env, kind="document", msg_id=9300, name="big.pdf")
    r = _media(env, p.id, range_="bytes=0-99")
    assert r.status_code == 206
    assert r.headers["content-type"] == "application/pdf"
    assert env["tg"].downloads == 0


def test_photo_keeps_legacy_full_download_path(env):
    """Photos are small; the 3.11.1 bounded full-download + FileResponse path
    is kept byte-identically (no streaming for media_type='photo')."""
    p = _seed(env, kind="photo", msg_id=9400)
    r = _media(env, p.id, range_="bytes=0-99")
    assert r.status_code == 206
    assert r.headers["content-type"] in ("image/jpeg", "application/octet-stream")
    assert env["tg"].downloads == 1          # legacy full download
    assert env["tg"].stream_calls == []      # ...and no streaming
    assert r.content == PAYLOAD[0:100]


# ------------------------------------------------------------------ frame branch gone
def test_frame_never_replaces_streamed_video(env, tmp_path):
    p = _seed(env, msg_id=9500)
    frame = env["tmp"] / "frames" / f"frame-{p.id}.jpg"
    frame.write_bytes(b"\xff\xd8\xff\xe0JPEGDATA" * 10)
    env["posts"].set_frame(p.id, str(frame), source="auto")
    env["conn"].commit()
    r = _media(env, p.id, range_="bytes=0-99")
    assert r.status_code == 206
    assert r.headers["content-type"] == "video/mp4"
    assert r.content == PAYLOAD[0:100]       # the video, not the JPEG frame
    # the frame still serves the card thumbnail:
    t = env["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
    assert t.status_code == 200
    assert t.content == frame.read_bytes()


def test_first_video_access_schedules_background_frame(env, monkeypatch):
    """3.12.0: streaming does not leave a local file, so the frame generator
    fetches the full file ITSELF through the bounded cache."""
    from app.core import frames as framesmod
    p = _seed(env, msg_id=9600)
    calls = []

    def fake_regen(video_path, *, out_dir, post_id, duration=None,
                   ffmpeg=None, rng=None):
        calls.append(post_id)
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(b"\xff\xd8\xff\xe0JPEGDATA")
        class R:
            path = out
            at_seconds = 1.0
        return R()

    monkeypatch.setattr(framesmod, "regenerate_frame", fake_regen)
    r = _media(env, p.id, range_="bytes=0-99")
    assert r.status_code == 206
    deadline = time.time() + 5
    while time.time() < deadline and env["posts"].get(p.id).frame_path is None:
        time.sleep(0.05)
    assert calls == [p.id]
    # the generator used the bounded full download exactly once:
    assert env["tg"].downloads == 1
    assert any(env["cache_dir"].iterdir())
