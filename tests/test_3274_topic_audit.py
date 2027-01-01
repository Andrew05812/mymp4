"""3.27.4 — per-topic caption audit (owner: «зайди в каждую тему...»).

Unit tests for the caption-marker matching + the topic walker, and an
endpoint wiring test through the real app fixture.
"""
from __future__ import annotations

import asyncio
import datetime
import sqlite3
import types as _types

import pytest
from fastapi.testclient import TestClient

from app.core import topic_audit as ta
from tests.test_3157_latency_publish import BOT, OWNER, H, FakeTelegram, _seed_video

TEMPLATE_MD = ("[🔥Поделиться с другом🔥](https://t.me/share/url?url=https://x)"
               " описание поста")
RENDERED = "🔥Поделиться с другом🔥 описание поста"


# ---------------------------------------------------------------- unit tests

def test_visible_text_collapses_markdown_links():
    assert ta.visible_text(TEMPLATE_MD) == RENDERED


def test_caption_ok_matches_rendered_and_rejects_empty():
    assert ta.caption_ok(RENDERED, TEMPLATE_MD) is True
    assert ta.caption_ok("  " + RENDERED + " ", TEMPLATE_MD) is True
    assert ta.caption_ok("", TEMPLATE_MD) is False
    assert ta.caption_ok(None, TEMPLATE_MD) is False
    assert ta.caption_ok(" completely other caption", TEMPLATE_MD) is False


def test_caption_ok_tolerates_interleaved_urls():
    """3.27.6c: rendered captions may interleave URLs between labels; the
    check must be per visible label, not a strict whole-template match
    (production dry-run flagged 1131/1131 good messages with the old rule)."""
    md = ("[\U0001f525Share](https://t.me/share/x)"
          "\n\n\U0001f193 Second line")
    interleaved = ("\U0001f525Share "
                   "https://t.me/share/x \U0001f193 Second line")
    assert ta.caption_ok(interleaved, md) is True
    assert ta.caption_ok("\U0001f525Share only", md) is False


class _Topic:
    def __init__(self, tid, top, title="Тема"):
        self.id = tid
        self.top_message = top
        self.title = title
        self.date = datetime.datetime(2026, 12, 1)


class _Msg:
    def __init__(self, mid, text=None, media=True):
        self.id = mid
        self.text = text
        self.media = object() if media else None
        self.date = datetime.datetime(2026, 12, 31)


class _TopicsRes:
    def __init__(self, topics):
        self.topics = topics


class _MsgsRes:
    def __init__(self, messages):
        self.messages = messages


class _FakeTg:
    """Serves one topic; replies walk DOWN via offset_id like Telethon."""

    def __init__(self, topics, per_topic):
        self.topics = topics
        self.per_topic = per_topic  # topic_id -> list[_Msg] newest first
        self.edits = []

    async def get_entity(self, chat):
        return _types.SimpleNamespace(forum=True)

    async def get_input_entity(self, chat):
        return "peer"

    async def __call__(self, req):
        name = type(req).__name__
        if name == "GetForumTopicsRequest":
            return _TopicsRes(self.topics)
        assert name == "GetRepliesRequest", name
        top = req.msg_id
        msgs = [m for t, lst in self.per_topic.items()
                if _TOP_OF[t].top_message == top for m in lst]
        msgs = sorted(msgs, key=lambda m: -m.id)
        if req.offset_id:
            msgs = [m for m in msgs if m.id < req.offset_id]
        return _MsgsRes(msgs[: req.limit])

    async def edit_message(self, entity, msg_id, *, text, parse_mode=None):
        self.edits.append((entity, msg_id, text, parse_mode))
        return object()


_TOP_OF = {}


@pytest.fixture
def forum():
    t1, t2 = _Topic(11, 101, "Новости"), _Topic(12, 202, "Юмор")
    _TOP_OF.clear()
    _TOP_OF.update({1: t1, 2: t2})
    per_topic = {
        1: [_Msg(150, RENDERED), _Msg(140, ""), _Msg(130, "старое"),
            _Msg(120, None, media=False)],
        2: [_Msg(250, RENDERED)],
    }
    return _FakeTg([t1, t2], per_topic)


def test_audit_forum_dry_run_counts_per_topic(forum):
    async def _run():
        return await ta.audit_forum(forum, "chat", TEMPLATE_MD, "<b>x</b>",
                                    max_scan_per_topic=100, max_fix=0)
    rep = asyncio.run(_run())
    assert rep["ok"] is True and rep["forum"] is True
    totals = rep["totals"]
    assert totals["topics"] == 2
    assert totals["scanned"] == 5
    assert totals["media"] == 4          # text-only message never counted
    assert totals["off_template"] == 2   # the empty + the stale caption
    assert totals["fixed"] == 0          # dry run
    assert forum.edits == []
    by_id = {t["id"]: t for t in rep["topics"]}
    assert by_id[11]["off_template"] == 2
    assert by_id[12]["off_template"] == 0


def test_audit_forum_fixes_off_template(forum):
    async def _run():
        return await ta.audit_forum(forum, "chat", TEMPLATE_MD, "<b>x</b>",
                                    max_scan_per_topic=100, max_fix=10)
    rep = asyncio.run(_run())
    assert rep["totals"]["fixed"] == 2
    assert len(forum.edits) == 2
    assert all(e[2] == "<b>x</b>" for e in forum.edits)


def test_audit_topic_error_is_per_topic_data():
    class _Boom(_FakeTg):
        async def __call__(self, req):
            if type(req).__name__ == "GetForumTopicsRequest":
                return _TopicsRes([_Topic(11, 101)])
            raise RuntimeError("TOPIC_ID_INVALID")

    async def _run():
        return await ta.audit_forum(_Boom([], {}), "chat",
                                    TEMPLATE_MD, "<b>x</b>")
    rep = asyncio.run(_run())
    assert rep["totals"]["errors"] == 1
    assert "TOPIC_ID_INVALID" in rep["topics"][0]["error"]


def test_audit_topic_retries_with_topic_id_root():
    """3.27.6b: TOPIC_ID_INVALID on the top_message root must be retried
    with the topic id itself (production: General + recreated topics)."""
    t = _Topic(77, 500)
    _TOP_OF.clear()
    _TOP_OF.update({9: t})

    class _Retrying(_FakeTg):
        async def __call__(self, req):
            name = type(req).__name__
            if name == "GetForumTopicsRequest":
                return _TopicsRes([t])
            if req.msg_id == 500:  # top_message root -> invalid
                raise RuntimeError("RPCError 400: TOPIC_ID_INVALID")
            assert req.msg_id == 77  # topic-id root works
            return _MsgsRes([_Msg(900, ""), _Msg(890, RENDERED)])

    async def _run():
        return await ta.audit_forum(_Retrying([t], {}), "chat",
                                    TEMPLATE_MD, "<b>x</b>")
    rep = asyncio.run(_run())
    topic = rep["topics"][0]
    assert topic["error"] is None
    assert topic["scanned"] == 2 and topic["off_template"] == 1


def test_audit_topic_reads_tl_message_field():
    """3.27.6e: raw ``client(request)`` returns TL messages with the caption
    in ``.message`` (no ``.text``); the old code read ``.text`` only and saw
    empty captions on every message."""
    t = _Topic(77, 500)
    _TOP_OF.clear()
    _TOP_OF.update({9: t})

    class _TLMsg:
        def __init__(self, mid, message):
            self.id = mid
            self.message = message
            self.media = object()
            self.date = datetime.datetime(2026, 12, 31)

    class _TLTg(_FakeTg):
        async def __call__(self, req):
            if type(req).__name__ == "GetForumTopicsRequest":
                return _TopicsRes([t])
            return _MsgsRes([_TLMsg(901, RENDERED), _TLMsg(902, "other")])

    async def _run():
        return await ta.audit_forum(_TLTg([t], {}), "chat",
                                    TEMPLATE_MD, "<b>x</b>")
    rep = asyncio.run(_run())
    topic = rep["topics"][0]
    assert topic["off_template"] == 1
    assert topic["samples"][0]["id"] == 902


def test_audit_topic_collects_off_template_samples():
    """3.27.6d: the report carries up to 3 off-template text samples so a
    false-positive rule (like the strict-substring one) is visible."""
    t = _Topic(77, 500)
    _TOP_OF.clear()
    _TOP_OF.update({9: t})

    class _SampleTg(_FakeTg):
        async def __call__(self, req):
            if type(req).__name__ == "GetForumTopicsRequest":
                return _TopicsRes([t])
            return _MsgsRes([_Msg(901, "totally different caption 1"),
                             _Msg(902, "totally different caption 2"),
                             _Msg(903, RENDERED)])

    async def _run():
        return await ta.audit_forum(_SampleTg([t], {}), "chat",
                                    TEMPLATE_MD, "<b>x</b>")
    rep = asyncio.run(_run())
    samples = rep["topics"][0]["samples"]
    assert len(samples) == 2
    assert samples[0]["id"] == 901 and "different" in samples[0]["text"]


# ------------------------------------------------------------- endpoint test

@pytest.fixture
def env(tmp_path):
    from app.api import build_app
    from app.core import auth as authmod
    from app.core import db as dbmod
    from app.core import events as evmod
    from app.core import rules as rulesmod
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
    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=FakeTelegram(), events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=tmp_path / "frames", auth_required=False)
    (tmp_path / "frames").mkdir(exist_ok=True)
    # the owner template must exist for the audit to have something to check
    conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) "
        "VALUES('rule.caption_mode','replace')")
    conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) "
        "VALUES('rule.caption_template',?)", (TEMPLATE_MD,))
    conn.commit()
    yield {"conn": conn, "app": app}
    conn.close()


def test_audit_topics_endpoint_wiring(env, monkeypatch):
    captured = {}

    async def _fake_audit_forum(client, chat, expected_md, edit_html, **kw):
        captured["kw"] = kw
        captured["expected_md"] = expected_md
        return {"ok": True, "forum": True, "topics": [],
                "totals": {"topics": 0, "scanned": 0, "media": 0,
                           "off_template": 0, "fixed": 0, "errors": 0,
                           "flood_stopped": False}}

    monkeypatch.setattr(ta, "audit_forum", _fake_audit_forum)
    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/audit-topics", headers=H(),
                   json={"max_scan_per_topic": 50, "max_fix": 3,
                         "max_topics": 2})
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
    assert captured["kw"] == {"max_scan_per_topic": 50, "max_fix": 3,
                              "max_topics": 2}
    assert "Поделиться" in captured["expected_md"]