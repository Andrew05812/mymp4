"""3.15.5 owner batch: the published-message sync.

Owner report: (a) post #5009 was delivered but the queue row kept
delivered_msg_id=NULL, so no «Опубликовано ↗» jump existed — the topic
routing send path discarded Telethon's return value; (b) editing a post in
the Mini App never changed the ALREADY published message; (c) «Новый кадр»
surfaced a scary timeout error although generation continued server-side.

Fixes under test here:
* processor._sent_msg_ids normalises Telethon send results;
* queue.set_delivered_msg_ids / repoint_delivery round-trip;
* publication_for falls back to delivered_msg_ids[0] for historical rows;
* PUT /api/posts/{id}/caption propagates via edit_message and reports the
  honest outcome (published_updated / publish_note);
* /api/rules/preview returns the safe HTML of the delivered caption.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
os.environ.setdefault("BOT_TOKEN", "TEST:BOT")
os.environ.setdefault("OWNER_ID", "1")
os.environ.setdefault("TARGET_CHAT", "-1000000000001")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest


# --------------------------------------------------------- _sent_msg_ids
def test_sent_msg_ids_normalises_telethon_results():
    from app.core.processor import _sent_msg_ids

    class M:
        def __init__(self, i):
            self.id = i

    assert _sent_msg_ids(None) == []
    assert _sent_msg_ids(M(11)) == [11]
    assert _sent_msg_ids([M(11), M(12)]) == [11, 12]
    assert _sent_msg_ids([M(11), None]) == [11]
    assert _sent_msg_ids(object()) == []  # no .id -> honest []


# ------------------------------------- delivered_msg_ids round-trip + fallback
def test_delivered_msg_ids_roundtrip_and_publication_fallback(db):
    from app.core.queue import Queue

    q = Queue(db.conn)
    q.enqueue(-1001234567890, 5009, media_type="album")
    task = q.claim(limit=1)[0]
    q.complete(task["id"], destination=-1004202424528)  # no delivered id (old bug)
    q.set_delivered_msg_ids(task["id"], [701, 702, 703])
    assert q.get_delivered_msg_ids(task["id"]) == [701, 702, 703]

    pub = q.publication_for(-1001234567890, 5009)
    assert pub is not None
    # historical rows kept delivered_msg_id NULL — the jump uses ids[0]
    assert pub["delivered_msg_id"] == 701

    # repoint_delivery moves a re-published album to the NEW message ids
    assert q.repoint_delivery(-1001234567890, 5009,
                              destination=-1004202424528,
                              delivered_msg_id=801, msg_ids=[801, 802])
    pub2 = q.publication_for(-1001234567890, 5009)
    assert pub2["delivered_msg_id"] == 801
    assert q.get_delivered_msg_ids(task["id"]) == [801, 802]

    # garbage never breaks bookkeeping: the last GOOD record stands
    q.set_delivered_msg_ids(task["id"], "not-a-list")
    assert q.get_delivered_msg_ids(task["id"]) == [801, 802]


# ------------------------------- PUT /caption propagates to the published msg
def _api_env(db, tg_client):
    import hashlib
    import hmac
    import time as _t
    import urllib.parse

    from fastapi.testclient import TestClient

    from app.api import build_app as build_app_mod
    from app.core import auth as authmod
    from app.core.events import EventLog
    from app.core.posts import PostStore
    from app.core.queue import Queue

    BOT, OWNER = "TEST:BOT", 1
    conn = db.conn
    app = build_app_mod(
        database=db,
        auth=authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                  max_age_seconds=3600),
        tg_client=tg_client, post_store=PostStore(conn), events=EventLog(conn),
        queue=Queue(conn))
    data = {"user": '{"id":%d}' % OWNER, "auth_date": str(int(_t.time())),
            "query_id": "QA"}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    h = {"X-Init-Data": urllib.parse.urlencode(data)}
    return TestClient(app), h


def _seed_post_and_delivery(db):
    conn = db.conn
    conn.execute(
        "INSERT INTO posts(id, source_id, account_id, origin_chat, origin_msg_id,"
        " grouped_id, kind, media_type, caption, caption_mode, caption_original,"
        " ts) VALUES(7,?,?,?,?,NULL,'video','video',?,'keep',?,1.0)",
        (-1001234567890, None, -1001234567890, 5009, "old text", "old text"))
    from app.core.queue import Queue
    q = Queue(conn)
    q.enqueue(-1001234567890, 5009, media_type="video")
    t = q.claim(limit=1)[0]
    q.complete(t["id"], destination=-1004202424528, delivered_msg_id=555)
    conn.commit()
    return q


class _RecordingClient:
    def __init__(self):
        self.edits = []

    async def is_connected(self):
        return True

    async def edit_message(self, entity, msg_id, *, text, parse_mode=None):
        self.edits.append((entity, msg_id, text, parse_mode))
        return object()


def test_caption_edit_updates_published_message(db):
    """Owner: «при изменении поста в мини аппке — менялось и там, где
    опубликовано». The PUT must edit the delivered message with the SAME
    safe-HTML conversion as the send path."""
    _seed_post_and_delivery(db)
    tg = _RecordingClient()
    c, h = _api_env(db, tg)
    r = c.put("/api/posts/7/caption", headers=h,
              json={"caption": "**новое** [x](https://t.me/y)",
                    "mode": "replace", "template": None})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["published_updated"] is True
    assert len(tg.edits) == 1
    ent, mid, text, pm = tg.edits[0]
    assert (ent, mid) == (-1004202424528, 555)
    assert "<b>новое</b>" in text  # to_html applied at the boundary
    assert pm == "HTML"


def test_caption_edit_without_publication_is_honest(db):
    """No delivery record -> the save still succeeds, but the response says
    nothing was propagated (never a fake «опубликовано обновлено»)."""
    conn = db.conn
    conn.execute(
        "INSERT INTO posts(id, source_id, account_id, origin_chat, origin_msg_id,"
        " grouped_id, kind, media_type, caption, caption_mode, caption_original,"
        " ts) VALUES(8,?,?,?,?,NULL,'video','video',?,'keep',?,1.0)",
        (-1001234567890, None, -1001234567890, 6000, "t", "t"))
    conn.commit()
    tg = _RecordingClient()
    c, h = _api_env(db, tg)
    r = c.put("/api/posts/8/caption", headers=h,
              json={"caption": "n", "mode": "replace", "template": None})
    assert r.status_code == 200
    d = r.json()
    assert d["published_updated"] is False
    assert d["publish_note"] is None  # never published: nothing to update
    assert tg.edits == []


def test_caption_edit_failure_surfaces_note(db):
    """A failing edit_message must NOT fake success — publish_note carries
    the honest reason while the local save still stands."""
    _seed_post_and_delivery(db)

    class Failing(_RecordingClient):
        async def edit_message(self, *a, **k):
            raise RuntimeError("flood")

    c, h = _api_env(db, Failing())
    r = c.put("/api/posts/7/caption", headers=h,
              json={"caption": "n", "mode": "replace", "template": None})
    assert r.status_code == 200
    d = r.json()
    assert d["published_updated"] is False
    assert "flood" in (d["publish_note"] or "")


# ------------------------------- rules preview returns delivered-shape HTML
def test_rules_preview_returns_html(db):
    c, h = _api_env(db, _RecordingClient())
    r = c.post("/api/rules/preview", headers=h, json={
        "caption_mode": "keep", "caption_template": "{source_title}",
        "original": "текст **важный** t.me/chan",
        "source_title": "Канал", "source_username": "chan",
        "category": "Категория"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert "html" in d and "<b>важный</b>" in d["html"]
    assert 'data-ext="1"' in d["html"]  # bare t.me autolink is clickable