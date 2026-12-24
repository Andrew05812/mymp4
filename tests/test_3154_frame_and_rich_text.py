"""3.15.4 owner batch: rich_text conversion + frame-send fixes.

Owner report: (a) «кадр к видео не генерируется» — Telethon Message.file
wraps ONLY photo/document, so the video frame extraction returned None and
the album send silently fell back; (b) no Telegram formatting anywhere —
captions carried literal **bold**/[link](url) markup.
"""
from __future__ import annotations

import asyncio
import os
import sys
import types

os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
os.environ.setdefault("BOT_TOKEN", "TEST:BOT")
os.environ.setdefault("OWNER_ID", "1")
os.environ.setdefault("TARGET_CHAT", "-1000000000001")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from app.core.rich_text import to_html


# ------------------------------------------------------------- rich_text
def test_bold_link_and_autolink():
    out = to_html("**жирный** и [текст](https://t.me/x) + https://a.example/p")
    assert "<b>жирный</b>" in out
    assert '<a data-ext="1" href="https://t.me/x">текст</a>' in out
    assert '<a data-ext="1" href="https://a.example/p">https://a.example/p</a>' in out


def test_italic_underline_strike_code():
    out = to_html("*курсив* __подчёркнутый__ ~~зачёркнутый~~ `код`")
    assert "<i>курсив</i>" in out
    assert "<u>подчёркнутый</u>" in out
    assert "<s>зачёркнутый</s>" in out
    assert "<code>код</code>" in out


def test_html_is_escaped_first_never_injected():
    out = to_html("<script>alert(1)</script> & 5<6 > 4")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out
    assert "&amp;" in out


def test_javascript_url_never_becomes_a_link():
    out = to_html("[жми](javascript:alert(1))")
    assert "<a" not in out
    assert "javascript:" in out  # stays literal text


def test_plain_text_only_escapes():
    assert to_html("обычный текст") == "обычный текст"
    assert to_html("a & b") == "a &amp; b"
    assert to_html(None) is None


def test_amp_in_url_escaped_once():
    out = to_html("https://e.example/p?x=1&y=2")
    assert "&amp;amp;" not in out          # never double-escaped
    assert 'href="https://e.example/p?x=1&amp;y=2"' in out


def test_owner_marketing_caption_renders():
    src = '**Скинь **кенту➡️  [**Щавель**](https://t.me/+lTnxTiYDH1plODk6)'
    out = to_html(src)
    assert "t.me/+lTnxTiYDH1plODk6" in out
    assert "](" not in out  # the md-link syntax must not survive


# ------------------------------------------------- frame: video file_id
class _FakeFile:
    def __init__(self, fid):
        self.id = fid


class _VideoMsg:
    """Telethon-shape: a VIDEO message where Message.file is None (the exact
    production shape that silently skipped frame generation)."""

    def __init__(self, mid=42):
        self.id = mid
        self.chat_id = -1001234567890
        self.media = types.SimpleNamespace(file=_FakeFile(777))
        self.video = types.SimpleNamespace(file_id=555)
        self.file = None  # <- Telethon: file wraps ONLY photo/document


class _NoFileMsg:
    """No file_id ANYWHERE — the frame must still work via origin resolution
    (media_cache resolves the source message and ignores the bare id)."""

    def __init__(self, mid=43):
        self.id = mid
        self.chat_id = -1001234567890
        self.media = types.SimpleNamespace(file=_FakeFile(888))
        self.file = None


def _processor(frame_dir, post=None):
    from app.core.processor import VideoProcessor

    class _PS:
        def get_by_origin(self, sid, mid):
            return post

        def set_frame(self, pid, path, source=None):
            pass

    return VideoProcessor(
        resolver=None, is_sent=lambda *a, **k: False, mark_sent=lambda *a, **k: None,
        events=None, target_chat=-1000000000001, category_of=lambda s: None,
        category_topic=lambda c: None, category_name=lambda c: "",
        source_info=lambda s: ("Chan", None),
        sink=None, post_store=_PS(), frame_dir=str(frame_dir))


def test_video_frame_uses_typed_media_file_id(tmp_path):
    from app.core import media_cache as mc

    calls = {}

    async def fake_dl(client, file_id, cache_dir, **kw):
        calls.update(file_id=file_id, **kw)
        p = tmp_path / "v.mp4"
        p.write_bytes(b"x" * 10)
        return p

    monkey_dl = fake_dl
    orig = mc.get_or_download

    async def patched(*a, **k):
        return await monkey_dl(*a, **k)

    mc.get_or_download = patched
    try:
        # processor imports media_cache lazily inside the function
        sys.modules["app.core.media_cache"] = mc
        p = _processor(tmp_path)
        got = asyncio.run(p._video_frame_path(None, _VideoMsg(), -100999))
        assert calls.get("file_id") == 555, "video file_id must be extracted"
        # regenerate_frame will fail on fake bytes -> best-effort None,
        # but the DOWNLOAD must have been attempted (old code: never tried)
        assert calls, "frame download must be attempted for videos"
        assert got is None or got  # either outcome: best-effort contract
    finally:
        mc.get_or_download = orig


# -------------------------------------------- media_cache: origin-only gate
class _FakeClient:
    def __init__(self, msg):
        self._msg = msg
        self.downloads = []

    async def get_messages(self, chat, ids=None):
        return [self._msg]

    async def download_media(self, target, file=None):
        self.downloads.append(target)
        with open(file, "wb") as f:
            f.write(b"video-bytes")


def test_origin_resolution_works_without_file_id(tmp_path):
    from app.core import media_cache

    class Msg:
        media = types.SimpleNamespace(file=None)

    client = _FakeClient(Msg())
    path = asyncio.run(media_cache.get_or_download(
        client, None, tmp_path, key="k1", media_type="video",
        origin_chat=-1001, origin_msg_id=7))
    assert path is not None and path.stat().st_size > 0
    assert client.downloads == [client._msg]  # the MESSAGE is the target


def test_no_media_message_fails_loudly(tmp_path):
    from app.core import media_cache

    class TextMsg:
        media = None

    client = _FakeClient(TextMsg())
    with pytest.raises(media_cache.DownloadFailed) as ei:
        asyncio.run(media_cache.get_or_download(
            client, None, tmp_path, key="k2", media_type="video",
            origin_chat=-1001, origin_msg_id=8))
    assert "no media" in str(ei.value)


def test_no_origin_and_no_file_id_still_none(tmp_path):
    from app.core import media_cache

    client = _FakeClient(object())
    got = asyncio.run(media_cache.get_or_download(
        client, None, tmp_path, key="k3", media_type="video"))
    assert got is None

# ------------------------------ API: detail carries src_link + html caption
def test_detail_endpoint_has_src_link_and_html_caption(db):
    """3.15.4 owner item 5: the preview must offer a jump to BOTH the source
    message (d.link) and the published one (dest_link), and captions must
    arrive as safe HTML (rendered_caption.html)."""
    import hashlib
    import hmac
    import urllib.parse

    from fastapi.testclient import TestClient

    from app.api import build_app as build_app_mod
    from app.core import auth as authmod
    from app.core.events import EventLog
    from app.core.posts import PostStore

    BOT = "TEST:BOT"
    OWNER = 1
    conn = db.conn
    conn.execute(
        "INSERT INTO posts(id, source_id, account_id, origin_chat, origin_msg_id,"
        " grouped_id, kind, media_type, caption, caption_mode, caption_original,"
        " ts) VALUES(1,?,?,?,?,NULL,'video','video',?,'keep',?,1.0)",
        (-1001234567890, None, -1001234567890, 4321,
         "**bold** [x](https://t.me/y)", "**bold** [x](https://t.me/y)"))
    conn.commit()
    import time as _t
    data = {"user": '{"id":%d}' % OWNER, "auth_date": str(int(_t.time())),
            "query_id": "QA"}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    h = {"X-Init-Data": urllib.parse.urlencode(data)}

    class FakeC:
        async def is_connected(self):
            return True

    app = build_app_mod(database=db,
                        auth=authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                                  max_age_seconds=3600),
                        tg_client=FakeC(), post_store=PostStore(conn),
                        events=EventLog(conn))
    c = TestClient(app)
    r = c.get("/api/posts/1", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["link"]["url"] == "https://t.me/c/1234567890/4321"  # stripped 100
    html_cap = (d.get("rendered_caption") or {}).get("html") or ""
    assert "<b>bold</b>" in html_cap
    assert '<a data-ext="1" href="https://t.me/y">x</a>' in html_cap


# ---------------- startup race: None client must NOT dead-letter ------------
def test_none_client_fails_retryably_not_dead_letter(db):
    """Prod 24.12: at restart the worker claimed tasks before the primary
    client connected; process(None, ...) dead-lettered real videos with the
    WRONG reason «message not found». A None client is transient."""
    import asyncio

    from app.core.processor import VideoProcessor
    from app.core.queue import Queue

    q = Queue(db.conn)
    q.enqueue(-1005550001, 911, media_type="video")
    task = q.claim(limit=1)[0]

    p = VideoProcessor(
        resolver=None, is_sent=lambda *a, **k: False, mark_sent=lambda *a, **k: None,
        events=None, target_chat=-1000000000001, category_of=lambda s: None,
        category_topic=lambda c: None, category_name=lambda c: "",
        source_info=lambda s: ("Chan", None), sink=None, post_store=None,
        frame_dir=None)
    out = asyncio.run(p.process(None, q, task))
    assert out == "retry"
    row = db.conn.execute(
        "SELECT status, last_error FROM queue WHERE id=?", (task["id"],)).fetchone()
    assert row["status"] != "dead_letter"
    assert "client not ready" in (row["last_error"] or "")
    # retryable: scheduled for a later attempt with backoff (never dead)
    row2 = db.conn.execute(
        "SELECT status, next_attempt_at FROM queue WHERE id=?",
        (task["id"],)).fetchone()
    assert row2["status"] == "retry_wait"  # STATUS_RETRY = backoff wait
    assert row2["next_attempt_at"] is not None


# ------------------------- 3.15.5: nesting + bare t.me links ---------------
def test_owner_nested_bold_inside_link_label():
    src = '**Скинь кенту➡️ [**Щавель**](https://t.me/+lTnxTiYDH1plODk6)'
    out = to_html(src)
    assert '<a data-ext="1" href="https://t.me/+lTnxTiYDH1plODk6"><b>Щавель</b></a>' in out


def test_bare_tme_links_autolink_with_scheme():
    out = to_html("канал t.me/+abcDEF и telegram.me/chan")
    assert '<a data-ext="1" href="https://t.me/+abcDEF">t.me/+abcDEF</a>' in out
    assert '<a data-ext="1" href="https://telegram.me/chan">telegram.me/chan</a>' in out


def test_bare_tme_inside_existing_anchor_is_not_doubled():
    out = to_html("[текст](https://t.me/x) и t.me/y")
    assert out.count("<a") == 2
    assert "href=\"https://t.me/y\"" in out
