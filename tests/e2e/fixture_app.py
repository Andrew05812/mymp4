"""Deterministic fixture instance of the tg-video Mini App for E2E / visual QA.

The fixture runs the real FastAPI app (app.api.build_app) and the real
frontend (index.html plus static/*.js) against a throwaway SQLite database
filled with synthetic data. Auth uses the real TelegramAuth HMAC check but a
dedicated fixture bot token, so production secrets, the production database
and the Telegram network are never touched.

Usage from the repository root:
    .venv/bin/python tests/e2e/fixture_app.py --port 8091 --workdir /tmp/qa340
    .venv/bin/python tests/e2e/fixture_app.py --print-initdata

Helpers used by visual_qa.py: seed(conn), build_fixture(workdir), init_data().
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import build_app
from app.core.auth import TelegramAuth
from app.core.db import Database, ThreadLocalConnection
from app.core.events import EventLog
from app.core.pause import PauseStore
from app.core.queue import Queue
from app.core.rules import RuleResolver
from app.core.sources import Source, SourceCache, SourceKind, enumerate_sources

FIXTURE_TOKEN = "1000000001:e2e-visual-qa-token"
OWNER_ID = 424242100


class _FakeEntity:
    def __init__(self, id_, title, username, broadcast=True, group=False,
                 members=None):
        self.id = id_
        self.title = title
        self.username = username
        self.broadcast = broadcast
        self.megagroup = group
        self.gigagroup = False
        self.bot = None
        self.user = None
        self.participants_count = members


class _MsgMedia:
    """A minimal InputMedia stand-in (truthy, so album/single send paths work).

    3.12.0: the size is what the streaming pipeline reads from the resolved
    message (``media_stream._file_info`` fallback), so the E2E can drive true
    Range streaming with the real player."""
    def __init__(self, id_="qa-media", size=2048):
        self.id = id_
        self.size = size


def _stable_id_key(ref) -> str:
    """Stable string key for a download reference.

    Since 2026-12-11 the production media pipeline passes the SOURCE MESSAGE
    object to download_media (Telethon resolves bare bot-file-id strings to
    None), so anything with an `.id` -- messages included -- must be handled.
    """
    if isinstance(ref, str):
        return ref
    return str(getattr(ref, "id", ref) or "")


def _color_for(file_id):
    """A stable, distinct RGB color derived from a file reference (so each album
    item renders its own real asset in the screenshots)."""
    import hashlib
    h = hashlib.sha1(_stable_id_key(file_id).encode("utf-8")).digest()
    return (h[0], h[1], h[2])


def _make_png(width: int, height: int, rgb) -> bytes:
    """Build a valid solid-color PNG using only the stdlib (no Pillow needed)."""
    import struct
    import zlib

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    r, g, b = rgb
    raw = bytearray()
    row = bytes([r, g, b]) * width
    for _ in range(height):
        raw.append(0)  # filter: none
        raw.extend(row)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


class _FakeDialog:
    """Minimal Dialog stand-in for sources.enumerate_sources()."""

    def __init__(self, id_, title, kind, username, members):
        self.id = id_
        self.name = title
        self.is_user = False
        self.is_group = kind == SourceKind.GROUP
        self.is_channel = kind == SourceKind.CHANNEL
        self.entity = _FakeEntity(id_, title, username,
                                  broadcast=(kind == SourceKind.CHANNEL),
                                  group=(kind == SourceKind.GROUP),
                                  members=members)


class FakeClient:
    """Telethon client stand-in: reports connected, performs no network I/O."""

    # Resolvable entities for the quick-add (C1) scenario in E2E. Read-only
    # reference table (never mutated) — intentionally class-level.
    _ENTITIES = {  # noqa: RUF012
        "technoreview": (1001, "ТехноОбзор", "technoreview", True, False, 184500),
        "newqa_channel": (2001, "QA Новый канал", "newqa_channel", True, False, 500),
        "qa_forum": (-2002, "QA Форум", "qa_forum", False, True, 60),
        # Resolvable AND present in the account dialogs, but not yet in the
        # fixture DB: refresh must pick it up exactly like production.
        "qa_newin_dialogs": (3001, "QA Новый эфир", "qa_newin_dialogs",
                             True, False, 1234),
        # A destination whose sends always time out (delivery_unknown scenario).
        "unstable": (999999, "Unstable", "unstable", True, False, 0),
    }

    def is_connected(self) -> bool:
        return True

    # -- 3.7.1: full Telethon surface for the AccountManager + forward paths --
    async def connect(self):
        self._connected = True

    async def disconnect(self):
        self._connected = False

    async def is_user_authorized(self) -> bool:
        return True

    def add_event_handler(self, handler, filter):
        self._handlers = getattr(self, "_handlers", [])
        self._handlers.append((handler, filter))

    async def qr_login(self):
        class _Qr:
            url = "https://qr.telegram.example/fixture"
        return _Qr()

    async def get_me(self):
        class _Me:
            id = 555001
            username = "qa_second_account"
        return _Me()

    async def get_message(self, chat, msg_id):
        class _Msg:
            def __init__(s):
                s.id = msg_id
                s.input_chat = chat
                s.media = self._media_for(msg_id)
                s.text = ""
        return _Msg()

    def _media_for(self, msg_id):
        """Size of the file behind a fake message. With --video-file the video
        messages carry the REAL video size (the player must get exactly those
        bytes); everything else stays at the small placeholder size."""
        video = getattr(self, "_video_bytes", None)
        if video is not None:
            # FR-09 E2E: media id carries the msg id so the fake sink can be
            # traced back to the exact post (custom-mode sends pass msg.media).
            return _MsgMedia(id_=f"qa-media-{msg_id}", size=len(video))
        return _MsgMedia(id_=f"qa-media-{msg_id}", size=2048)

    #: injected-message registry (msg_id -> _Msg) so get_messages(ids=[...])
    #: can serve REAL album members (grouped_id/chat_id/media) for the
    #: FR-02/FR-03 intake-recovery path — a synthetic reply without
    #: grouped_id would make every recovery fail validation.
    injected = None

    async def remember_injected(self, msg):
        if self.injected is None:
            self.injected = {}
        self.injected[int(msg.id)] = msg

    async def get_messages(self, chat, ids=None, limit=None):
        ids = list(ids) if ids else []
        if self.injected:
            out = [self.injected[i] for i in ids if i in self.injected]
            if len(out) == len(ids):
                return out
        class _Msg:
            def __init__(s, mid):
                s.id = mid
                s.input_chat = chat
                s.media = self._media_for(mid)
                s.text = ""
        return [_Msg(i) for i in ids]

    async def send_file(self, chat, media, *, caption=None, reply_to=None,
                        parse_mode=None, **kw):
        # 3.15.0: the custom-forward path sends with parse_mode/caption kwargs
        # (FR-06 caption clamp); the fake must accept the real Telethon surface.
        if getattr(chat, "id", None) == 999999:
            raise TimeoutError("simulated network timeout (unstable sink)")
        self._sends = getattr(self, "_sends", [])
        self._sends.append(("file", media, caption,
                            getattr(chat, "id", chat), reply_to))
        class _R:
            id = 700000 + len(self._sends)
        return _R()

    async def send_message(self, chat, text, **kw):
        if getattr(chat, "id", None) == 999999:
            raise TimeoutError("simulated network timeout (unstable sink)")
        self._sends = getattr(self, "_sends", [])
        self._sends.append(("message", text, text,
                            getattr(chat, "id", chat), None))
        class _R:
            id = 710000 + len(self._sends)
        return _R()

    async def forward_messages(self, dest, msgs, from_peer=None, reply_to=None):
        if getattr(dest, "id", None) == 999999:
            raise TimeoutError("simulated network timeout (unstable sink)")
        self._sends = getattr(self, "_sends", [])
        self._sends.append(("forward", list(msgs), None,
                            getattr(dest, "id", dest), reply_to))
        return list(msgs)

    async def download_media(self, target, file=None, **kw):
        """Write a REAL, valid PNG (distinct color per source) to `file`.

        This lets the E2E exercise the genuine media pipeline (source ->
        download -> disk cache -> HTTP serve -> browser render) with actual
        renderable bytes, and lets a test assert the cache avoids re-download.

        `target` is the source Message object in the production pipeline since
        2026-12-11 (a bare file_id string is still accepted for legacy tests).
        """
        key = _stable_id_key(target)
        self._downloads = getattr(self, "_downloads", {})
        self._downloads[key] = self._downloads.get(key, 0) + 1
        if file:
            # 2026-12-11: with --video-file the fixture serves a REAL, browser
            # decodable video (e.g. a small WebM) for video messages so the
            # playback E2E asserts genuine decoding; photos keep the PNG.
            video = getattr(self, "_video_bytes", None)
            # The resolved fake Message from get_messages() carries no .video
            # attribute, so the cache path suffix (derived from the item's
            # media_type by the production code) is the reliable video signal.
            # NB: production downloads atomically via a "*.part" temp file,
            # so the suffix check must look past ".part".
            fname = str(file).lower()
            if fname.endswith(".part"):
                fname = fname[: -len(".part")]
            is_video = (getattr(target, "video", None) is not None
                        or fname.endswith(".mp4"))
            payload = (video if video is not None and is_video
                       else _make_png(160, 100, _color_for(target)))
            print(f"[fixture] download_media key={key} "
                  f"file={Path(file).name} "
                  f"video_bytes={'set ' + str(len(video)) if video is not None else 'None'} "
                  f"is_video={is_video} -> {'video' if payload is video else 'png'}",
                  file=sys.stderr, flush=True)
            with open(file, "wb") as fh:
                fh.write(payload)
        return file

    def _doc_bytes(self, n: int) -> bytes:
        """Deterministic document-ish payload of exactly n bytes."""
        head = b"%PDF-1.4\n%fixture\n"
        body = (b"0 1 2 3 " * ((n - len(head)) // 6 + 1))[: n - len(head)]
        return head + body

    # 3.14.3 (E3): QA-only mid-stream transport-cut window. When armed via
    # POST /qa-fixture/midstream, the NEXT range request with offset>0 gets
    # small chunks and the transfer DIES after the first chunk (the server
    # then ends the body earlier than the declared Content-Length -- a
    # genuine incomplete body for the browser, not a fake 200). Bounded by
    # `fails` and a time window so no other phase can be affected.
    _qa_midstream = {"until": 0.0, "fails": 0}

    def iter_download(self, msg, *, offset=0, limit=None, chunk_size=None,
                      request_size=None, file_size=None, dc_id=None, **kw):
        """Fake of Telethon's chunked download (3.12.0 true-streaming path).

        Yields slices of the fixture media starting at ``offset`` -- mirroring
        ``iter_download(offset=..., limit=...)`` -- so the production
        streaming generator (and its Range accounting) is exercised end to
        end. The E2E asserts via ``_stream_calls`` that ONLY the requested
        slice was fetched (no full-file download).
        """
        media = getattr(msg, "media", None)
        size = int(getattr(media, "size", 0) or 0)
        if file_size:
            size = int(file_size)
        video = getattr(self, "_video_bytes", None)
        payload = (video if video is not None and size == len(video)
                   else self._doc_bytes(size or 2048))
        chunk = int(chunk_size or 512 * 1024)
        # 3.14.3 E3: consume one "fail" for this request when the window is
        # armed and this is a continuation (offset>0) request; small chunks
        # guarantee >1 chunk even for the small fixture clip.
        qa_cut = False
        qa = self._qa_midstream
        if (qa["fails"] > 0 and time.time() < qa["until"]
                and (qa.get("any_offset") or int(offset) > 0)):
            qa_cut = True
            qa["fails"] -= 1
            chunk = min(chunk, 32 * 1024)
        self._stream_calls = getattr(self, "_stream_calls", [])
        self._stream_calls.append({"offset": int(offset), "limit": limit,
                                   "chunk_size": chunk, "file_size": size})

        class _It:
            def __init__(s):
                s._pos = 0        # bytes consumed so far (within this download)
                s.closed = False

            def __aiter__(s):
                return s

            async def __anext__(s):
                if s.closed:
                    raise StopAsyncIteration
                i = s._pos                     # chunks emitted so far
                if limit is not None and i >= int(limit):
                    raise StopAsyncIteration
                start = offset + i * chunk
                if start >= len(payload):
                    raise StopAsyncIteration
                # 3.14.2 FIX: yield SEQUENTIAL chunks. The old fake returned a
                # cumulative prefix (payload[offset : offset+(i+1)*chunk]) on
                # every step, which let multi-chunk consumers pass without the
                # generator ever seeing real chunk boundaries — the same class
                # of bug the 3.14.0 FakeStreamClient audit found in product
                # test fakes.
                #
                # ARGUMENT SEMANTICS (verified against the installed Telethon):
                # app/core/media_stream.py::_open_iter calls this with
                # limit=ceil(total/MAX_CHUNK) — i.e. a CHUNK COUNT, exactly
                # Telethon's _iter_download/RequestIter convention ("limit is
                # the total amount of items that the iterator should return").
                # (The public client.iter_download's limit is bytes — a
                # different method; this fake models the one the app actually
                # exercises.) offset = absolute byte start; chunk_size = bytes
                # per yielded chunk; chunk i covers
                # [offset+i*chunk, offset+(i+1)*chunk), last one trimmed to EOF.
                # The consumer (telegram_range_stream) additionally truncates
                # the final chunk to the requested Range, as it must with real
                # Telethon when a 512 KB GetFile overruns the range.
                if qa_cut and s._pos >= 1:
                    # first chunk already delivered: the transfer dies here,
                    # mid-body. The app ends the response early -> the
                    # browser receives fewer bytes than Content-Length.
                    raise ConnectionError(
                        "QA mid-stream cut (fixture 3.14.3 E3)")
                end = min(start + chunk, len(payload))
                data = payload[start:end]
                s._pos += 1
                return data

            def close(s):
                s.closed = True
                self._stream_closed = getattr(self, "_stream_closed", 0) + 1

        return _It()

    async def get_entity(self, ref):
        # A numeric channel/user id is a valid peer (e.g. a destination).
        try:
            n = int(ref)
            return _FakeEntity(n, f"Channel {n}", None, broadcast=True, group=False, members=0)
        except (ValueError, TypeError):
            pass
        key = str(ref).strip()
        if key.startswith("@"):
            key = key[1:]
        ent = self._ENTITIES.get(key)
        if ent is None:
            raise ValueError("no such public channel or group")
        id_, title, username, broadcast, group, members = ent
        return _FakeEntity(id_, title, username, broadcast, group, members)

    async def iter_dialogs(self, limit=None):
        """The account's dialogs: every seeded source plus the extra entities
        not in the fixture DB yet (mirrors the production dialog list)."""
        seen = set()
        for sid, title, kind, user, mem, _c, _a in SOURCES:
            seen.add(sid)
            yield _FakeDialog(sid, title, kind, user, mem)
        for key, (id_, title, username, _b, group, members) in \
                self._ENTITIES.items():
            # newqa_channel is resolvable but NOT in the dialogs: it must stay
            # out of the source list (tests the "not in dialogs" C1 branch).
            if id_ in seen or key == "newqa_channel":
                continue
            kind = SourceKind.GROUP if group else SourceKind.CHANNEL
            yield _FakeDialog(id_, title, kind, username, members)


def init_data(token: str = FIXTURE_TOKEN, owner_id: int = OWNER_ID,
              auth_date: int | None = None, **extra) -> str:
    """Build a Telegram-signed initData string for the fixture owner."""
    auth_date = int(auth_date if auth_date is not None else time.time())
    user = {"id": owner_id, "first_name": "QA", "last_name": "Fixture",
            "username": "qa_fixture", "language_code": "ru"}
    fields = {
        "auth_date": str(auth_date),
        "query_id": "AAFqa-fixture-query",
        "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False),
    }
    fields.update(extra)
    check_string = "\n".join("%s=%s" % (k, v) for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check_string.encode("utf-8"),
                              hashlib.sha256).hexdigest()
    return urlencode(fields)


CATEGORIES = [
    ("Новости", 101, 15),
    ("Кино", 102, 60),
    ("Музыка", 103, 0),
    ("Документалистика", 104, 120),
]

# id, title, kind, username, members, category index, archived
SOURCES = [
    (1001, "ТехноОбзор", SourceKind.CHANNEL, "technoreview", 184500, 0, False),
    (1002, "КиноНаходки", SourceKind.CHANNEL, "kinonahodki", 92300, 1, False),
    (1003, "Музыкальный архив", SourceKind.CHANNEL, None, 12045, 2, True),
    (1004, "Документалки HD", SourceKind.CHANNEL, "docuhd", 48900, 3, False),
    (1005, "Видеочат Кухня", SourceKind.GROUP, "kitchen_chat", 3412, None, False),
    (1006, "Очень длинное название канала для проверки переноса строк и обрезки "
           "текста на узком экране", SourceKind.CHANNEL, "long_name_channel",
     1204500, 0, False),
    (1007, "Ретро-клипы", SourceKind.GROUP, "retro_clips", 812, 2, True),
    (1008, "Природа 4K", SourceKind.CHANNEL, None, 77000, 3, False),
    (-1009, "Форум: обсуждение видео", SourceKind.GROUP, "video_forum", 5601, None, True),
    (1010, "Ночные сериалы", SourceKind.CHANNEL, "night_series", 31200, 1, False),
    (1011, "Соседи: объявления", SourceKind.GROUP, None, 214, None, False),
    (1012, "Аниме-дайджест", SourceKind.CHANNEL, "anime_digest", 263780, 0, False),
]

PAUSED = [1008, 1010]

EVENTS = [
    ("video.delivered", 1001, "ТехноОбзор", 41, "ok", None, "1080p, 42 MB"),
    ("video.filtered", 1002, "КиноНаходки", 38, "ok", None, "12s < 60s"),
    ("video.retry", 1002, "КиноНаходки", 39, "error", "FloodWait 120s", None),
    ("source.access_lost", 1008, "Природа 4K", 40, "error", "private channel", None),
    ("video.duplicate", 1012, "Аниме-дайджест", 41, "ok", None, "already sent"),
    ("video.dead_letter", 1010, "Ночные сериалы", 42, "error", "3 attempts", None),
]

# status, source_id, tg_msg_id, attempts, last_error
QUEUE_ROWS = [
    ("pending", 1001, 5001, 0, None),
    ("pending", 1012, 5002, 0, None),
    ("processing", 1002, 5003, 1, None),
    ("sending", 1004, 5004, 2, None),
    ("retry_wait", 1010, 5005, 2, "FloodWait 120s"),
    ("dead_letter", 1008, 5006, 3, "3 attempts"),
    ("delivery_unknown", 1006, 5007, 1, "timeout"),
    ("succeeded", 1001, 5008, 0, None),
    ("cancelled", 1011, 5009, 0, None),
]


def seed(conn: sqlite3.Connection) -> Database:
    """Fill a fresh database with categories, assignments, archive, pauses,
    events and queue rows covering every UI state."""
    database = Database(conn)
    cat_ids = [database.create_category(name, topic, mins)
               for name, topic, mins in CATEGORIES]
    for sid, _title, _kind, _user, _members, cat_idx, archived in SOURCES:
        if cat_idx is not None:
            database.set_assignment(sid, cat_ids[cat_idx])
        if archived:
            database.archive(sid)
    database.bulk_archive([s[0] for s in SOURCES if s[6]])
    return database




def seed_queue(conn: sqlite3.Connection) -> None:
    now = time.time()
    for status, source_id, msg_id, attempts, err in QUEUE_ROWS:
        conn.execute(
            "INSERT INTO queue(source_id, tg_msg_id, media_type, detected_at,"
            " enqueued_at, attempts, status, last_error, idempotency)"
            " VALUES(?,?,'video',?,?,?,?,?,?)",
            (source_id, msg_id, now, now, attempts, status, err,
             "%s:%s" % (source_id, msg_id)))
    conn.commit()


def seed_events(conn) -> None:
    log = EventLog(conn)
    for etype, sid, title, msg_id, status, err, detail in EVENTS:
        log.record(etype, source_id=sid, source_title=title, tg_msg_id=msg_id,
                   status=status, error=err, detail=detail,
                   dest_chat=-100999000111, correlation="fixture")


def seed_posts(post_store, conn) -> None:
    """Seed a realistic spread of posts (video/photo/album/doc/link/text) for a
    few sources so the content-management UI has data to show."""
    class M:
        def __init__(self, **kw):
            self.video = kw.get("video"); self.photo = kw.get("photo")
            self.gif = kw.get("gif", False); self.video_note = kw.get("video_note")
            self.document = kw.get("document"); self.animation = None
            self.text = kw.get("text", "")
            self.id = kw.get("id", 0)

    # source 1001 (ТехноОбзор, public @technoreview): video + photo + link + text
    class _V:
        id = "seed-video-5008"
        size = 2048
    class _VP:
        id = "seed-photo-5010"
        size = 2048
    class _VD:
        id = "seed-doc-5020"
        size = 2048
    class _AV:
        id = "seed-album-video-6102"
        size = 2048
    class _AP:
        id = "seed-album-photo-6101"
        size = 2048
    post_store.capture_single(source_id=1001, origin_chat=-1001, origin_msg_id=5008,
                              message=M(video=_V(), text="Новый обзор гаджета"), account_id=1)
    post_store.capture_single(source_id=1001, origin_chat=-1001, origin_msg_id=5010,
                              message=M(photo=_VP(), text="Скриншот продукта"), account_id=1)
    post_store.capture_single(source_id=1001, origin_chat=-1001, origin_msg_id=5011,
                              message=M(text="https://example.com/review"), account_id=1)
    post_store.capture_single(source_id=1001, origin_chat=-1001, origin_msg_id=5012,
                              message=M(text="Короткий текст без медиа"), account_id=1)
    # 3.12.0: an album whose SECOND attachment is a video (the production
    # #58837 shape: photo first, video second) so the E2E can verify
    # multi-attachment streaming exactly like the user report.
    album2 = [M(id=6101, photo=_AP(), text="Альбом с видео"),
              M(id=6102, video=_AV())]
    post_store.capture_album(source_id=1001, origin_chat=-1001, grouped_id="grp-1001",
                             messages=album2, account_id=1)
    # source 1002 (КиноНаходки, @kinonahodki): an album of 3 photos
    album = [M(id=6001, photo=1, text="Кадр из фильма #1"),
             M(id=6002, photo=1), M(id=6003, photo=1)]
    post_store.capture_album(source_id=1002, origin_chat=-1002, grouped_id="grp-1002",
                             messages=album, account_id=1)
    # source 1003 (a private group, no username): a document
    post_store.capture_single(source_id=1003, origin_chat=-1003, origin_msg_id=5020,
                              message=M(document=1, text="Друг с сайта"), account_id=1)
    # 3.13.0 E2E: a post with an EXPLICIT operator caption (template mode) so
    # the browser suite can verify preview==send rendering end-to-end.
    p3130 = post_store.capture_single(
        source_id=1001, origin_chat=-1001, origin_msg_id=7313,
        message=M(photo=_VP(), text="оригинальный текст поста 3.13.0"), account_id=1)
    post_store.set_caption(
        p3130.id, caption="Пост {date}: {original_caption}",
        mode="replace", template="Пост {date}: {original_caption}")
    conn.commit()


def build_fixture(workdir: Path):
    """Create the throwaway DB and return the objects the app factory needs."""
    workdir = Path(workdir)
    if workdir.exists():
        shutil.rmtree(workdir)
    (workdir / "data").mkdir(parents=True)
    backups = workdir / "backups"
    backups.mkdir(parents=True)

    conn = ThreadLocalConnection(workdir / "data" / "data.db", timeout=30)
    conn.row_factory = sqlite3.Row
    database = seed(conn)
    seed_queue(conn)
    seed_events(conn)
    pause_store = PauseStore(conn)
    for sid in PAUSED:
        pause_store.pause(sid, reason="fixture")
    return conn, database, pause_store, backups


def make_app(workdir: Path, *, auth_required: bool = False,
             owner_id: int | None = None, backup_dir: Path | None = None,
             video_file: str | None = None):
    """Build the real FastAPI app around a fresh fixture database.

    ``auth_required`` / ``owner_id`` (3.7.5) let the E2E exercise the hardened
    release profile (password gate + allow-list + owner identity). Defaults keep
    the long-standing auth-off behavior used by the earlier E2E suites.
    """
    conn, database, pause_store, backups = build_fixture(workdir)

    from app.core import backup as backup_mod
    backup_mod.BACKUP_DIR = backup_dir or backups
    # Isolation (D8): keep restore safety snapshots and the backup script
    # inside the throwaway workdir. Without this the fixture would write
    # into the production data dir and run the production backup script.
    backup_mod.DATA_DIR = workdir / "data"
    script = workdir / "backup_db.py"
    script.write_text(
        "import shutil, time\n"
        f"shutil.copy2({str(workdir / 'data' / 'data.db')!r},"
        f" {str(backup_mod.BACKUP_DIR)!r} + '/data-' + time.strftime('%Y%m%d-%H%M%S') + '.sqlite3')\n",
        encoding="utf-8",
    )
    backup_mod.BACKUP_SCRIPT = script
    # One deliberately corrupt copy (old) for the negative path...
    (backup_mod.BACKUP_DIR / "data-20261125-030000.sqlite3").write_bytes(b"fixture")
    # ...and one valid copy (newest) taken from the seeded database.
    import datetime
    import sqlite3 as _sq
    valid = backup_mod.BACKUP_DIR / "data-20261201-000000.sqlite3"
    _s = _sq.connect(str(workdir / "data" / "data.db"))
    _t = _sq.connect(str(valid))
    _s.backup(_t); _t.close(); _s.close()
    old_ts = time.mktime(datetime.datetime(2026, 11, 25, 3, 0).timetuple())
    os.utime(backup_mod.BACKUP_DIR / "data-20261125-030000.sqlite3", (old_ts, old_ts))

    cache = SourceCache(ttl=3600.0)
    cache.set([Source(id=sid, title=title, kind=kind, username=user, members=mem)
               for sid, title, kind, user, mem, _c, _a in SOURCES])
    events = EventLog(conn)
    queue = Queue(conn, eventlog=events, worker_id="fixture")
    rules = RuleResolver(conn)

    # 3.7.0 content-management layer: posts, access, accounts, frames dir.
    from app.core.accounts import AccountStore
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    post_store = PostStore(conn)
    access = Access(conn, owner_id=owner_id)
    account_store = AccountStore(conn)
    seed_posts(post_store, conn)
    frame_dir = workdir / "frames"
    frame_dir.mkdir(parents=True, exist_ok=True)

    client = FakeClient()
    if video_file:
        client._video_bytes = Path(video_file).read_bytes()
        print(f"[fixture] --video-file received: {video_file} "
              f"({len(client._video_bytes)} B)", file=sys.stderr, flush=True)
    else:
        print("[fixture] no --video-file: videos will be served as PNG",
              file=sys.stderr, flush=True)

    # 3.7.1: wire the REAL capture pipeline the same way app.py does, so the
    # E2E can drive real post capture (the only faked part is Telegram event
    # delivery — see the /api/_qa/inject-message endpoint below).
    from app.core.account_manager import AccountManager
    from app.core.capture import PostCapture
    # FR-02/FR-03 (product-completion): the fixture mirrors production wiring —
    # capture failures and album anomalies are journalled in the intake store.
    from app.core.intake import IntakeErrorStore
    fixture_intake = IntakeErrorStore(conn)
    post_capture = PostCapture(post_store, intake_store=fixture_intake)

    async def _fixture_intake_readd(row: dict) -> None:
        """Mirrors app.py _intake_readd: WHOLE-album atomic recovery for
        capture failures with a recorded id list; album_overflow is refused."""
        import json as _json
        stage = row.get("stage")
        src = row.get("source_id")
        msg_id = row.get("tg_msg_id")
        if not src or not msg_id:
            raise RuntimeError("insufficient context to re-add this message")
        if stage == "capture":
            d = _json.loads(row.get("detail") or "{}")
            ids = d.get("item_msg_ids") or []
            gid = d.get("grouped_id")
            if gid is not None and d.get("phase") == "flush" and ids:
                await post_capture.recover_album(
                    client, src, int(gid), ids,
                    account_id=row.get("account_id"))
                return
            msg = await client.get_messages(src, ids=msg_id)
            msg = (msg or [None])[0] if isinstance(msg, list) else msg
            if msg is None:
                raise RuntimeError("source message is no longer available")
            await post_capture.on_message(msg, source_id=src,
                                          account_id=row.get("account_id"))
            return
        if stage == "album_overflow":
            raise RuntimeError(
                "album group exceeds the Telegram 10-item cap; retry cannot "
                "fix the anomaly")
        raise RuntimeError(f"unknown intake stage: {stage}")

    def _qa_client_factory(session_name):
        return FakeClient()

    async def _qa_on_event(account_id, message):
        await post_capture.on_message(message, source_id=message.chat_id,
                                      account_id=account_id)

    account_manager = AccountManager(
        account_store, _qa_client_factory, on_event=_qa_on_event,
        source_account_of=lambda cid: None)  # QA: explicit account_id is passed
    account_manager.set_primary_client(client)

    async def fixture_refresher() -> int:
        """Production refresh_sources semantics: enumerate the client's
        dialogs and replace the cache, without any Telegram I/O."""
        items = await enumerate_sources(client)
        cache.set(items)
        return len(items)

    # Flush all seeded rows to the on-disk file so the per-thread connections
    # used by the serving threads (event loop + API threadpool) see them.
    conn.commit()
    app = build_app(database=database, auth=TelegramAuth(FIXTURE_TOKEN, OWNER_ID,
                     enforce_owner=not auth_required),
                     tg_client=client, root_dir=ROOT, source_cache=cache,
                     refresher=fixture_refresher, avatar_cache=None, events=events, queue=queue,
                     target_chat=-9001,

                     pause_store=pause_store, rule_resolver=rules,
                     db_lock=threading.RLock(),
                     post_store=post_store, access=access,
                     account_store=account_store, account_manager=account_manager,
                     frame_dir=frame_dir,
                     auth_required=auth_required,
                     # 2026-12-11: the SAME ticket-key derivation as production
                     # app.py (domain-separated HMAC of the bot token) so the
                     # E2E exercises the real native <video> streaming flow.
                     media_ticket_key=hmac.new(FIXTURE_TOKEN.encode("utf-8"),
                                               b"tg-video:media-ticket-v1",
                                               hashlib.sha256).digest(),
                     intake_store=fixture_intake,
                     intake_readd=_fixture_intake_readd)

    # QA-only: simulate an incoming Telegram message and drive it through the
    # REAL PostCapture (the isolated-transport boundary). Production has no such
    # endpoint; messages arrive via Telethon's on_new_message instead.
    @app.post('/api/_qa/inject-message', include_in_schema=False)
    async def inject_message(body: dict):
        source_id = int(body.get("source_id", 0))
        msg_id = int(body.get("msg_id", 0))
        kind = body.get("kind", "photo")

        class _Media:
            id = body.get("file_id") or f"qafile-{msg_id}"
            size = 2048
            file_name = (f"doc_{msg_id}.pdf" if kind == "document" else None)

        class _Msg:
            pass
        m = _Msg()
        m.id = msg_id
        m.chat_id = source_id
        m.text = body.get("caption", "")
        m.grouped_id = body.get("grouped_id")
        m.gif = False
        m.video_note = None
        m.animation = None
        m.document = _Media() if kind == "document" else None
        m.video = _Media() if kind == "video" else None
        m.photo = _Media() if kind in ("photo", "album") else None
        await client.remember_injected(m)
        await post_capture.on_message(m, source_id=source_id,
                                      account_id=body.get("account_id"))
        return {"ok": True, "source_id": source_id, "msg_id": msg_id}

    # QA-only (3.14.3 E3): arm a bounded mid-stream transport-cut window.
    # While armed, the next range request with offset>0 gets small chunks and
    # dies after the first chunk (genuine incomplete body vs Content-Length).
    @app.post('/qa-fixture/midstream', include_in_schema=False)
    async def qa_midstream(body: dict):
        window_s = float(body.get("window_s", 5.0))
        fails = int(body.get("fails", 1))
        FakeClient._qa_midstream["until"] = time.time() + window_s
        FakeClient._qa_midstream["fails"] = fails
        FakeClient._qa_midstream["any_offset"] = bool(body.get("any_offset"))
        return {"ok": True, "window_s": window_s, "fails": fails,
                "any_offset": bool(body.get("any_offset"))}

    # QA-only (3.12.0): streaming diagnostics for the E2E -- how many Range
    # slices the fake Telethon client was asked to fetch (offset/limit) and
    # how many iterators were closed, plus the full-file download counters.
    # This is the in-process proof that only the requested slice was fetched
    # (no full download) and that abandoned streams release their iterator.
    # QA-only (FR-06 correctness pass): arm the three honest route states for
    # the browser E2E — routing_mode=topics + two Topics (one with an active
    # min_duration filter), and a way to simulate a pre-v16 post by clearing
    # meta_json. TEST FIXTURE ONLY — never in the production contract.
    @app.post('/api/_qa/fr06-setup', include_in_schema=False)
    async def qa_fr06_setup(body: dict):
        if body.get("routing_mode") == "topics":
            database.set_routing_mode("topics")
            # MIXED-STATE topic (final blocker closure pass): a proven
            # caption violation PLUS an unverifiable numeric filter on a
            # pre-v16 post — the tri-state priority (INCOMPATIBLE >
            # UNKNOWN) must render it as ✕ with the proven reason, never as
            # a bare "unknown". Distinct chat_id: route_topics collapses
            # duplicate (chat, forum) destinations.
            database.insert_topic(
                name="FR06-MIX", chat_id=-1007770003, forum_topic_id=13,
                policy={"allow_video": True, "min_duration": 60,
                        "exclude_keywords": "fr06-mixed"})
        min_dur = body.get("min_duration")
        if min_dur is not None:
            # DISTINCT destinations: route_topics collapses duplicate
            # (chat_id, topic_forum_id) pairs into one record.
            database.insert_topic(name="FR06-OK", chat_id=-1007770001,
                                  policy={"allow_video": True})
            database.insert_topic(
                name="FR06-SHORT", chat_id=-1007770002,
                policy={"allow_video": True, "min_duration": int(min_dur)})
        return {"ok": True}

    @app.post('/api/_qa/kill-meta', include_in_schema=False)
    async def qa_kill_meta(body: dict):
        conn.execute("UPDATE posts SET meta_json=NULL WHERE id=?",
                     (int(body.get("post_id", 0)),))
        conn.commit()
        return {"ok": True}

    @app.get('/api/_qa/sent', include_in_schema=False)
    async def qa_sent():
        """FR-09 E2E: the fake sink's recorded deliveries, so the test can
        compare PREVIEW ids == HTTP ids == SINK ids. Native forwards record
        ("forward", [msg...], None); custom sends record ("file", media, c)."""
        out = []
        for order, rec in enumerate(getattr(client, "_sends", [])):
            if len(rec) == 3:  # legacy shape (defensive)
                k, m, c = rec
                dest, reply_to = None, None
            else:
                k, m, c, dest, reply_to = rec
            if k == "forward":
                for msg in (m or []):
                    out.append({"kind": k, "order": order,
                                "msg_id": int(getattr(msg, "id", 0)),
                                "dest": dest, "reply_to": reply_to})
            else:
                mid = getattr(m, "id", None)
                if mid is None and isinstance(m, (str, int)):
                    mid = str(m)  # custom sends pass the raw file_id
                out.append({"kind": k, "order": order, "media_id": mid,
                            "caption": c, "dest": dest, "reply_to": reply_to})
        return {"sends": out}

    @app.post('/api/_qa/reset-sent', include_in_schema=False)
    async def qa_reset_sent():
        client._sends = []
        return {"ok": True}

    @app.get('/api/_qa/stream-stats', include_in_schema=False)
    async def stream_stats():
        return {
            "stream_calls": list(getattr(client, "_stream_calls", [])),
            "stream_closed": getattr(client, "_stream_closed", 0),
            "downloads": dict(getattr(client, "_downloads", {})),
            "video_bytes": (len(client._video_bytes)
                            if getattr(client, "_video_bytes", None)
                            else None),
        }

    import telegram_mock
    from fastapi.responses import HTMLResponse

    index_html = (ROOT / 'index.html').read_text(encoding='utf-8')
    sdk_tag = '<script src="https://telegram.org/js/telegram-web-app.js"></script>'

    @app.get('/qa', include_in_schema=False)
    def qa(theme: str = 'light', initdata: str = ''):
        js = telegram_mock.mock_js(theme, initdata or init_data())
        html = index_html.replace(sdk_tag, '<script>' + js + '</script>', 1)
        return HTMLResponse(html)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--workdir",
                        default=str(Path(tempfile.gettempdir()) / "qa-fixture"))
    parser.add_argument("--print-initdata", action="store_true")
    parser.add_argument("--auth", action="store_true",
                        help="run with the hardened profile (AUTH_REQUIRED, allow-list)")
    parser.add_argument("--video-file", default=None,
                        help="serve these real bytes (e.g. a small WebM) for "
                             "video messages so a browser can actually play them")
    args = parser.parse_args()
    if args.print_initdata:
        print(init_data())
        return
    import uvicorn
    app = make_app(Path(args.workdir), auth_required=args.auth,
                   owner_id=OWNER_ID if args.auth else None,
                   video_file=args.video_file)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
