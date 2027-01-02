"""3.27.9 — caption FORMAT ground truth: labels present but URLs visible
as plain text = broken hyperlink formatting (owner: «гиперссылки
отображаются обычными ссылками»). The chat sweep must classify and repair
these, and never re-edit a healthy caption."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core import topic_audit as ta
from tests.test_3157_latency_publish import H
from tests.test_3270_auto_frames import env  # noqa: F401 — pytest fixture

MD = ("[\U0001f525Share](https://t.me/share/x)\n\n"
      "\U0001f193 Second line\n[\U0001f446Click\U0001f446](https://t.me/y)")


def test_format_ok_rejects_visible_urls_and_raw_markdown():
    assert ta.format_ok("\U0001f525Share \U0001f193 Second line "
                        "\U0001f446Click\U0001f446") is True
    assert ta.format_ok("\U0001f525Share https://t.me/share/x") is False
    assert ta.format_ok("[\U0001f525Share](https://t.me/share/x)") is False
    assert ta.format_ok("") is True  # empty is the caption_ok job, not fmt


def test_format_ok_with_entities_accepts_anchored_urls():
    """3.27.10: a URL covered by a TextUrl/Url entity is clickable —
    healthy. Uncovered URLs (plain text) stay broken."""

    class MessageEntityTextUrl:  # name must match Telethon's entity type
        def __init__(s, off, ln):
            s.offset = off
            s.length = ln

    anchored = "\U0001f525Share https://t.me/share/x done"
    off = anchored.index("https://")
    # covered -> healthy
    assert ta.format_ok(anchored, [MessageEntityTextUrl(
        off, len("https://t.me/share/x"))]) is True
    # uncovered -> broken (plain text URL)
    assert ta.format_ok(anchored, [MessageEntityTextUrl(0, 3)]) is False
    # raw markdown is broken even with entities present
    assert ta.format_ok("[x](https://t.me/y)", [MessageEntityTextUrl(0, 2)]) is False


def test_raw_caption_prefers_message_field():
    class _M:
        message = "labels only"
        entities = [1, 2]
        text = "[unparsed](https://t.me/x)"

    raw, ents = ta.raw_caption(_M())
    assert raw == "labels only"
    assert ents == [1, 2]

    class _Legacy:  # only .text (e.g. old fakes)
        text = "fallback"

    raw2, ents2 = ta.raw_caption(_Legacy())
    assert raw2 == "fallback"
    assert ents2 == []


def test_audit_topic_counts_off_format_separately():
    import asyncio
    import datetime
    import sqlite3

    class _Topic:
        id = 9
        title = "T"
        top_message = 500
        date = datetime.datetime(2026, 12, 31)

    class _Msg:
        def __init__(s, mid, text):
            s.id = mid
            s.message = text
            s.media = object()
            s.date = datetime.datetime(2026, 12, 31)

    class _Res:
        def __init__(s, msgs):
            s.messages = msgs

    class _Tg:
        calls = 0

        async def __call__(s, req):
            if type(req).__name__ == "GetForumTopicsRequest":
                return _Res([_Topic()]) if s.calls == 0 else _Res([])
            s.calls += 1
            if s.calls == 1:
                return _Res([])  # topics list page empty afterwards
            return _Res([_Msg(901, "\U0001f525Share "
                                   "https://t.me/share/x "
                                   "\U0001f193 Second line "
                                   "\U0001f446Click\U0001f446")])

        async def get_input_entity(s, chat):
            return object()

        async def edit_message(s, *a, **kw):
            return None

    conn = sqlite3.connect(":memory:")  # audit_topic does not touch the DB
    _ = conn

    # Drive audit_topic directly with a single-topic forum.
    t = _Topic()

    class _Tg2(_Tg):
        async def __call__(s, req):
            if type(req).__name__ == "GetForumTopicsRequest":
                return _Res([t])
            return _Res([_Msg(901, "\U0001f525Share "
                                   "https://t.me/share/x "
                                   "\U0001f193 Second line "
                                   "\U0001f446Click\U0001f446"),
                         _Msg(902, "\U0001f525Share \U0001f193 Second "
                                   "line \U0001f446Click\U0001f446")])

    out = asyncio.run(ta.audit_topic(_Tg2(), "chat", t, MD, "<b>x</b>",
                                     max_scan=50, max_fix=0))
    assert out["media"] == 2
    assert out["off_template"] == 0
    assert out["off_format"] == 1
    assert out["samples"][0]["id"] == 901


def test_chat_sweep_repairs_broken_format_and_spares_healthy(env, monkeypatch):
    database, tg = env["db"], env["tg"]
    database.conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) "
        "VALUES('rule.caption_mode','replace')")
    database.conn.execute(
        "INSERT OR REPLACE INTO settings(key,value) "
        "VALUES('rule.caption_template', ?)", (MD,))
    database.conn.commit()

    class M:
        def __init__(s, i, text):
            s.id = i
            s.text = text
            s.message = text
            s.entities = []
            s.media = object()

    healthy = ("\U0001f525Share \U0001f193 Second line "
               "\U0001f446Click\U0001f446")  # labels, no visible URLs
    broken = ("\U0001f525Share https://t.me/share/x \U0001f193 Second "
              "line \U0001f446Click\U0001f446")
    msgs = [M(20, healthy), M(19, broken), M(18, "")]

    async def _iter(chat, limit=None, max_id=0, **kw):
        for m in msgs:
            if not int(max_id) or int(m.id) < int(max_id):
                yield m

    edits = []

    async def _edit(chat, msg_id, text=None, parse_mode=None, **kw):
        edits.append(msg_id)

    monkeypatch.setattr(tg, "iter_messages", _iter, raising=False)
    monkeypatch.setattr(tg, "edit_message", _edit, raising=False)
    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/repair-captions-chat", headers=H(),
                   json={"max_edits": 50, "scan_limit": 100, "max_id": 0})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["scanned"] == 3
        assert d["ok_count"] == 1         # healthy untouched
        assert d["off_format"] == 1       # broken hyperlink
        assert d["off_template"] == 1     # missing caption
        assert d["edited"] == 2
    assert edits == [19, 18]