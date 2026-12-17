"""FR-06 (correctness pass) — the three honest route states.

COMPATIBLE  — every active filter verified against real metadata and passed;
INCOMPATIBLE— a filter violation is proven;
UNKNOWN     — an active filter's data is not verifiable (old pre-v16 post, or
              a field Telegram never provided for a numeric filter).

UNKNOWN must never be rendered as a green check (COMPATIBLE) nor as a proven
violation (INCOMPATIBLE) — in the JSON API and in the processor: an unknown
required condition on the SEND path is a safe refusal, never a silent pass.
All assertions go through the REAL JSON API (JSON bodies), not Python calls.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from datetime import datetime
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core.accounts import AccountStore
from app.core.auth import TelegramAuth
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue
from app.core.rules import RuleResolver

BOT = "TEST:BOT"
OWNER = 1


def _initdata(uid: int = OWNER) -> str:
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


H = {"X-Init-Data": _initdata()}


class _F:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Msg:
    def __init__(self, *, mid=1, video=None, photo=None, document=None,
                 text="", grouped_id=None):
        self.id = mid
        self.text = text
        self.date = datetime(2026, 12, 17, 12, 0, 0)
        self.chat_id = 1001
        self.media = f"media-{mid}"
        self.video = video
        self.photo = photo
        self.document = document
        self.gif = False
        self.video_note = None
        self.animation = None
        self.grouped_id = grouped_id


def _video(mid=1, duration=90, w=1920, h=1080, size=1000, name=None, mime=None):
    return _Msg(mid=mid, video=_F(duration=duration, size=size, w=w, h=h,
                                  file_name=name, mime_type=mime))


def _photo(mid=1, w=640, h=480):
    sizes = [_F(w=w, h=h)] if w else None
    return _Msg(mid=mid, photo=_F(sizes=sizes))


def _doc(mid=1, name="a.pdf", mime="application/pdf", size=10):
    return _Msg(mid=mid, document=_F(file_name=name, mime_type=mime, size=size))


@pytest.fixture()
def env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "uk.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    posts = PostStore(conn)
    access = Access(conn)
    account_store = AccountStore(conn)
    auth = TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)

    class TgFake:
        def is_connected(self):
            return True

    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=TgFake(), events=el,
                    queue=queue, pause_store=None,
                    rule_resolver=RuleResolver(conn), source_cache=None,
                    refresher=None, post_store=posts, access=access,
                    account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield {"db": db, "conn": conn, "queue": queue, "posts": posts,
           "client": TestClient(app), "tmp": tmp_path}
    conn.close()


def _topic(env, name, policy, chat=-5001, forum=11):
    tid = env["db"].insert_topic(name=name, chat_id=chat, forum_topic_id=forum,
                                 policy=policy)
    env["conn"].execute(
        "INSERT OR REPLACE INTO sources(channel_id, category_id) VALUES (1001, "
        "(SELECT id FROM categories LIMIT 1))")
    env["conn"].commit()
    return tid


def _cat(env):
    cat = env["db"].create_category("C1", topic_id=7, min_seconds=0)
    env["conn"].execute(
        "INSERT OR REPLACE INTO sources(channel_id, category_id) VALUES (1001, ?)",
        (cat,))
    env["conn"].commit()
    return cat


def _preview(env, post_id):
    r = env["client"].post("/api/topics/route-preview",
                           json={"post_id": post_id}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def _states(d):
    return {r["topic_id"]: r.get("state") for r in (d.get("route") or [])}


def _cap(env, msg, mid):
    return env["posts"].capture_single(source_id=1001, origin_chat=1001,
                                       origin_msg_id=mid, message=msg)


def _kill_meta(env, post_id):
    env["conn"].execute("UPDATE posts SET meta_json=NULL WHERE id=?", (post_id,))
    env["conn"].commit()


# 1–6: OLD posts (meta_json NULL) with active filters -> UNKNOWN ----------
@pytest.mark.parametrize("policy,field", [
    ({"min_duration": 60}, "duration"),          # 1
    ({"max_duration": 600}, "duration"),         # 2
])
def test_old_video_numeric_filters_are_unknown(env, policy, field):
    _cat(env)
    _topic(env, "T", dict(policy, allow_video=True))
    p = _cap(env, _video(), 11)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = d["route"][0]
    assert rec["state"] == "unknown"
    assert field in rec["meta_unverified_fields"]
    assert d["unknown_destinations"], "unknown destination must be listed separately"
    assert d["unknown_destinations"][0]["topic_name"] == "T"
    assert d["unknown_destinations"][0]["destination"]


def test_old_photo_resolution_is_unknown(env):
    _cat(env)
    _topic(env, "T", {"allow_photo": True, "min_resolution": 720})
    p = _cap(env, _photo(w=None, h=None), 12)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "unknown"
    assert "resolution" in d["route"][0]["meta_unverified_fields"]


def test_old_document_mime_filter_is_unknown(env):
    _cat(env)
    _topic(env, "T", {"allow_document": True, "file_mimes": "application/pdf"})
    p = _cap(env, _doc(), 13)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "unknown"
    assert "mime" in d["route"][0]["meta_unverified_fields"]


def test_old_document_ext_filter_is_unknown(env):
    _cat(env)
    _topic(env, "T", {"allow_document": True, "file_exts": "pdf"})
    p = _cap(env, _doc(), 14)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "unknown"
    assert "file_name" in d["route"][0]["meta_unverified_fields"]


def test_old_post_no_active_filters_is_still_compatible(env):
    """Unknown data must NOT produce false refusals for INACTIVE filters."""
    _cat(env)
    _topic(env, "T", {"allow_video": True})
    p = _cap(env, _video(), 15)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "compatible"
    assert not d["unknown_destinations"]


# 7–8: NEW v16 posts ------------------------------------------------------
def test_new_post_full_metadata_is_compatible(env):
    _cat(env)
    _topic(env, "T", {"allow_video": True, "min_duration": 60})
    p = _cap(env, _video(duration=90), 16)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "compatible"
    assert d["route"][0]["reason"] is None


def test_new_post_really_missing_field_uses_send_rule(env):
    """v16 metadata present but the field genuinely absent (a document whose
    MIME never arrived) + an active MIME filter: the SAME verified refusal
    the send path applies — honest, never a silent pass."""
    _cat(env)
    _topic(env, "T", {"allow_document": True, "file_mimes": "application/pdf"})
    p = _cap(env, _doc(mime=None), 17)
    assert p.meta is not None  # v16 metadata exists
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "incompatible"
    assert "MIME" in (d["route"][0]["reason"] or "")


# 9–10: proven incompatibilities ------------------------------------------
def test_topic_type_mismatch_is_incompatible(env):
    _cat(env)
    _topic(env, "T", {"allow_video": False})
    p = _cap(env, _video(), 18)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "incompatible"
    assert "не разрешён" in (d["route"][0]["reason"] or "")


def test_proven_duration_violation_is_incompatible(env):
    _cat(env)
    _topic(env, "T", {"allow_video": True, "min_duration": 100})
    p = _cap(env, _video(duration=90), 19)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "incompatible"
    assert "90с" in (d["route"][0]["reason"] or "")


# 11: three topics, three states in ONE response ---------------------------
def test_three_topics_three_states(env):
    _cat(env)
    _topic(env, "OK", {"allow_video": True}, forum=21)
    _topic(env, "NO", {"allow_video": True, "min_duration": 100}, forum=22)
    _topic(env, "MAYBE", {"allow_video": True, "min_resolution": 720}, forum=23)
    p = _cap(env, _video(duration=90, w=None, h=None), 20)
    d = _preview(env, p.id)
    by_forum = {}
    for r in d["route"]:
        by_forum[r["topic_forum_id"]] = r
    assert by_forum[21]["state"] == "compatible"
    assert by_forum[22]["state"] == "incompatible"
    assert by_forum[23]["state"] == "unknown"
    assert "resolution" in by_forum[23]["meta_unverified_fields"]
    # the destinations contract is unchanged (reason is None -> planned)
    assert len(d["destinations"]) >= 1


# 12–14: albums -------------------------------------------------------------
def _album(env, mid0, **kw):
    msgs = [_Msg(mid=mid0 + i,
                 video=_F(duration=90, size=100, w=1920, h=1080))
            for i in range(2)]
    for m in msgs:
        m.grouped_id = 77
    return env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=77, messages=msgs)


def test_album_full_metadata_compatible(env):
    _cat(env)
    _topic(env, "T", {"allow_album": True})
    p = _album(env, 30)
    d = _preview(env, p.id)
    assert d["album_violation"] is None
    assert d["route"][0]["state"] == "compatible"


def test_album_old_metadata_unknown(env):
    _cat(env)
    _topic(env, "T", {"allow_album": True, "min_duration": 60})
    p = _album(env, 31)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    assert d["route"][0]["state"] == "unknown"
    assert "duration" in d["route"][0]["meta_unverified_fields"]


def test_album_late_merged_element_stays_visible(env):
    """A late batch merged into the canonical post is reflected in meta_json —
    the preview sees the full composition (regression: FR-06 merge defect)."""
    _cat(env)
    _topic(env, "T", {"allow_album": True})
    p = _album(env, 40)
    late = [_Msg(mid=42, video=_F(duration=90, size=1, w=10, h=10))]
    late[0].grouped_id = 77
    env["posts"].capture_album(source_id=1001, origin_chat=1001,
                               grouped_id=77, messages=late)
    d = _preview(env, p.id)
    items = env["posts"].get(p.id).meta["items"]
    assert [it["msg_id"] for it in items] == [40, 41, 42]
    assert d["route"][0]["state"] == "compatible"


# processor: UNKNOWN on the SEND path is a safe refusal, never a pass ------
def test_processor_refuses_unverifiable_video(env):
    """A video whose duration never arrived + an active min_duration filter:
    the processor dead-letters the task (never sends it as compatible)."""
    from app.core.processor import VideoProcessor
    from app.core.events import EventLog as _EL
    _cat(env)
    # a duration/resolution filter that CANNOT be verified from the live
    # metadata (width/height never arrived) must dead-letter the task — the
    # processor never skips an unknown mandatory condition.
    env["conn"].execute(
        "INSERT OR REPLACE INTO category_settings(category_id, min_resolution) "
        "VALUES ((SELECT id FROM categories LIMIT 1), 720)")
    env["conn"].commit()

    sent = []

    class Sink:
        async def send_file(self, *a, **k):
            sent.append(a)
            return True
        async def send_album(self, *a, **k):
            sent.append(a)
            return True

    q = env["queue"]
    proc = VideoProcessor(
        resolver=RuleResolver(env["conn"]), is_sent=env["db"].is_sent,
        mark_sent=env["db"].mark_sent, events=EventLog(env["conn"]),
        target_chat=-100, category_of=lambda sid: 1,
        category_topic=lambda cid: 7, category_name=lambda cid: "C1",
        source_info=lambda sid: ("Chan", "ch"), sink=Sink(),
        post_store=env["posts"])

    class C:
        async def get_messages(self, peer, ids):
            return _video(mid=51, duration=None, w=None, h=None)

    import asyncio
    q.enqueue(1001, 51)
    t = q.claim(limit=1)[0]
    st = asyncio.run(proc.process(C(), q, t))
    assert st == "failed"
    assert sent == []
    row = env["conn"].execute("SELECT last_error FROM queue").fetchone()
    assert "resolution" in (row["last_error"] or "")


def test_processor_never_auto_sends_zero_duration_under_filter(env):
    """Backwards-compatible honesty: a video whose duration never arrived is
    recorded as 0 by media_meta and a min_duration filter then REFUSES it —
    unknown never becomes an approved send."""
    from app.core.processor import VideoProcessor
    from app.core.events import EventLog as _EL
    _cat(env)
    env["conn"].execute(
        "INSERT OR REPLACE INTO category_settings(category_id, min_duration) "
        "VALUES ((SELECT id FROM categories LIMIT 1), 60)")
    env["conn"].commit()
    sent = []

    class Sink:
        async def send_file(self, *a, **k):
            sent.append(a)
            return True
        async def send_album(self, *a, **k):
            sent.append(a)
            return True

    q = env["queue"]
    proc = VideoProcessor(
        resolver=RuleResolver(env["conn"]), is_sent=env["db"].is_sent,
        mark_sent=env["db"].mark_sent, events=EventLog(env["conn"]),
        target_chat=-100, category_of=lambda sid: 1,
        category_topic=lambda cid: 7, category_name=lambda cid: "C1",
        source_info=lambda sid: ("Chan", "ch"), sink=Sink(),
        post_store=env["posts"])

    class C:
        async def get_messages(self, peer, ids):
            return _video(mid=55, duration=None)

    import asyncio
    q.enqueue(1001, 55)
    t = q.claim(limit=1)[0]
    st = asyncio.run(proc.process(C(), q, t))
    assert st == "filtered"
    assert sent == []


def test_processor_sends_when_filter_inactive(env):
    """Backwards compatibility: no active duration filter -> the same
    duration-less video is delivered normally."""
    from app.core.processor import VideoProcessor
    from app.core.events import EventLog as _EL
    _cat(env)
    sent = []

    class Sink:
        async def send_file(self, *a, **k):
            sent.append(a)
            return True
        async def send_album(self, *a, **k):
            sent.append(a)
            return True

    q = env["queue"]
    proc = VideoProcessor(
        resolver=RuleResolver(env["conn"]), is_sent=env["db"].is_sent,
        mark_sent=env["db"].mark_sent, events=EventLog(env["conn"]),
        target_chat=-100, category_of=lambda sid: 1,
        category_topic=lambda cid: 7, category_name=lambda cid: "C1",
        source_info=lambda sid: ("Chan", "ch"), sink=Sink(),
        post_store=env["posts"])

    class C:
        async def get_messages(self, peer, ids):
            return _video(mid=52, duration=None)

    import asyncio
    q.enqueue(1001, 52)
    t = q.claim(limit=1)[0]
    st = asyncio.run(proc.process(C(), q, t))
    assert st == "succeeded", st
    assert sent