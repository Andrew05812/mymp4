"""TRI-STATE PRIORITY (final blocker closure pass) — INCOMPATIBLE > UNKNOWN.

A PROVEN violation (a filter demonstrably breached on the data we HAVE) must
never be masked by other unknown fields, and a proven violation on a
metadata-less post is INCOMPATIBLE — never "unknown". Verified through the
REAL JSON API on BOTH paths: the topics route preview (per-record `state`)
and the legacy preview (allowed=False + concrete reason). Plus the safety
invariant: an honest UNKNOWN is never a basis for an unsafe send.
"""
from __future__ import annotations

import hashlib
import hmac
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
    data["hash"] = hmac.new(secret, check.encode(),
                            hashlib.sha256).hexdigest()
    return urlencode(data)


H = {"X-Init-Data": _initdata()}


class _F:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Msg:
    def __init__(self, *, mid=1, video=None, photo=None, document=None,
                 text="", caption=None, grouped_id=None):
        self.id = mid
        self.text = text
        self.caption = caption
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


def _video(mid=1, duration=90, w=1920, h=1080, size=1000, caption=None):
    return _Msg(mid=mid, text=caption or "",
                video=_F(duration=duration, size=size, w=w, h=h))


@pytest.fixture()
def env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "tp.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    posts = PostStore(conn)
    access = Access(conn)
    account_store = AccountStore(conn)
    auth = TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                        max_age_seconds=3600)
    resolver = RuleResolver(conn)

    class TgFake:
        def is_connected(self):
            return True

    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=TgFake(), events=el,
                    queue=queue, pause_store=None,
                    rule_resolver=resolver, source_cache=None,
                    refresher=None, post_store=posts, access=access,
                    account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield {"db": db, "conn": conn, "queue": queue, "posts": posts,
           "resolver": resolver, "client": TestClient(app), "tmp": tmp_path}
    conn.close()


def _cat(env, **rules):
    cat = env["db"].create_category("C1", topic_id=7, min_seconds=0)
    if rules:
        env["resolver"].save_category_rules(cat, dict(rules))
    env["conn"].execute(
        "INSERT OR REPLACE INTO sources(channel_id, category_id) "
        "VALUES (1001, ?)", (cat,))
    env["conn"].commit()
    return cat


def _topic(env, name, policy, chat=-5001, forum=11):
    return env["db"].insert_topic(name=name, chat_id=chat, forum_topic_id=forum,
                                  policy=policy)


def _preview(env, post_id):
    r = env["client"].post("/api/topics/route-preview",
                           json={"post_id": post_id}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def _rec(env, d, name):
    names = d.get("topic_names") or {}
    for r in (d.get("route") or []):
        if names.get(r["topic_id"]) == name or True:
            pass
    for r in (d.get("route") or []):
        tname = r.get("topic_name") or names.get(r["topic_id"])
        if tname == name:
            return r
    raise AssertionError(f"topic {name!r} not in route: {d.get('route')}")


def _cap(env, msg, mid):
    return env["posts"].capture_single(source_id=1001, origin_chat=1001,
                                       origin_msg_id=mid, message=msg)


def _kill_meta(env, post_id):
    env["conn"].execute("UPDATE posts SET meta_json=NULL WHERE id=?",
                        (post_id,))
    env["conn"].commit()


# --- 1: no metadata + forbidden media type -> INCOMPATIBLE ----------------
def test_1_old_post_forbidden_type_is_incompatible_not_unknown(env):
    _cat(env, allow_video=False)
    _topic(env, "T1", {"allow_video": False})
    p = _cap(env, _video(), 101)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T1")
    assert rec["state"] == "incompatible"
    assert rec["reason"] and "не разрешён" in rec["reason"]
    # legacy path agrees
    assert d["legacy"]["allowed"] is False
    assert d["legacy"]["reason"] and "не разрешён" in d["legacy"]["reason"]


# --- 2: no metadata + forbidden video + unknown duration -> INCOMPATIBLE --
def test_2_old_post_type_violation_not_masked_by_unknown_duration(env):
    _cat(env, allow_video=False, min_duration=60)
    _topic(env, "T2", {"allow_video": False, "min_duration": 60})
    p = _cap(env, _video(), 102)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T2")
    assert rec["state"] == "incompatible"
    # legacy: proven breach wins, reason is the TYPE violation
    assert d["legacy"]["allowed"] is False
    assert d["legacy"]["reason"] and "не разрешён" in d["legacy"]["reason"]
    # control: an allowed type + the SAME unknown duration stays UNKNOWN
    _topic(env, "T2OK", {"allow_video": True, "min_duration": 60},
           chat=-5002, forum=12)
    d2 = _preview(env, p.id)
    rec2 = _rec(env, d2, "T2OK")
    assert rec2["state"] == "unknown"
    assert "duration" in (rec2.get("meta_unverified_fields") or [])


# --- 3: unknown duration + proven keyword violation -> INCOMPATIBLE -------
def test_3_unknown_duration_does_not_mask_keyword_violation(env):
    _cat(env, allow_video=True, min_duration=60,
         exclude_keywords="badword")
    _topic(env, "T3", {"allow_video": True, "min_duration": 60,
                       "exclude_keywords": "badword"})
    p = _cap(env, _video(caption="hello badword here"), 103)
    _kill_meta(env, p.id)  # duration unknown, but caption IS known data
    d = _preview(env, p.id)
    rec = _rec(env, d, "T3")
    assert rec["state"] == "incompatible"
    assert rec["reason"] and "запрещённое слово" in rec["reason"]
    assert d["legacy"]["allowed"] is False
    assert d["legacy"]["reason"] and "запрещённое слово" in d["legacy"]["reason"]


# --- 4: unknown numeric fields + proven type restriction -> INCOMPATIBLE --
def test_4_unknown_resolution_field_cannot_hide_proven_type_refusal(env):
    _cat(env, allow_document=False, min_size=500)
    _topic(env, "T4", {"allow_document": False, "min_size": 500})
    doc = _Msg(mid=104, document=_F(file_name="a.pdf",
                                    mime_type="application/pdf", size=9999))
    p = _cap(env, doc, 104)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T4")
    assert rec["state"] == "incompatible"
    assert rec["reason"] and "не разрешён" in rec["reason"]
    assert d["legacy"]["allowed"] is False


# --- 5: several unknowns, no proven violation -> UNKNOWN ------------------
def test_5_several_unknowns_without_violation_stay_unknown(env):
    _cat(env, allow_video=True, min_duration=60, min_size=100,
         min_resolution=720)
    _topic(env, "T5", {"allow_video": True, "min_duration": 60,
                       "min_size": 100, "min_resolution": 720})
    p = _cap(env, _video(), 105)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T5")
    assert rec["state"] == "unknown"
    assert d["legacy"]["allowed"] is None
    assert "не подтверждены" in d["legacy"]["reason"]


# --- 6: complete metadata, no violation -> COMPATIBLE ---------------------
def test_6_full_metadata_no_violation_is_compatible(env):
    _cat(env, allow_video=True, min_duration=60, min_size=100)
    _topic(env, "T6", {"allow_video": True, "min_duration": 60,
                       "min_size": 100})
    p = _cap(env, _video(), 106)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T6")
    assert rec["state"] == "compatible"
    assert not rec.get("meta_unverified_fields")
    assert d["legacy"]["allowed"] is True
    assert d["legacy"]["reason"] is None


# --- 7: complete metadata, proven violation -> INCOMPATIBLE ---------------
def test_7_full_metadata_proven_violation_is_incompatible(env):
    _cat(env, allow_video=True, min_duration=600)
    _topic(env, "T7", {"allow_video": True, "min_duration": 600})
    p = _cap(env, _video(duration=90), 107)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T7")
    assert rec["state"] == "incompatible"
    assert rec["reason"] and "длительность" in rec["reason"]
    assert d["legacy"]["allowed"] is False
    assert d["legacy"]["reason"] and "длительность" in d["legacy"]["reason"]


# --- 8: several proven violations AND unknown fields in ONE record --------
def test_8_mixed_record_proven_wins_with_honest_unknown_tail(env):
    _cat(env, allow_video=True, min_duration=60, min_size=100,
         exclude_keywords="badword")
    _topic(env, "T8", {"allow_video": True, "min_duration": 60,
                       "min_size": 100, "exclude_keywords": "badword"})
    p = _cap(env, _video(caption="plain badword"), 108)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T8")
    # the record carries BOTH facts: the proven breach decides the state,
    # the unverifiable fields are disclosed, never hidden.
    assert rec["state"] == "incompatible"
    assert rec["reason"] and "запрещённое слово" in rec["reason"]
    assert rec.get("meta_unverified_fields")
    assert d["legacy"]["allowed"] is False
    assert d["legacy"]["reason"] and "запрещённое слово" in d["legacy"]["reason"]


# --- safety invariant: UNKNOWN is never an unsafe send ---------------------
def test_unknown_state_is_not_a_basis_for_send(env):
    """An UNKNOWN destination is never a send target: it is reported
    separately (unknown_destinations) and excluded from `destinations` —
    the allow-list the send path consumes. The processor-side refusal
    itself is pinned by test_fr06_unknown_states.py."""
    from app.core.rules import active_filter_gaps
    cat = _cat(env, allow_video=True, min_duration=60)
    _topic(env, "T9", {"allow_video": True, "min_duration": 60})
    p = _cap(env, _video(), 109)
    _kill_meta(env, p.id)
    d = _preview(env, p.id)
    rec = _rec(env, d, "T9")
    assert rec["state"] == "unknown"
    # not an allowed destination
    dest_ids = {x["topic_id"] for x in d["destinations"]}
    assert rec["topic_id"] not in dest_ids
    assert any(x["topic_id"] == rec["topic_id"]
               for x in d["unknown_destinations"])
    # and the send-path model still sees an unverifiable gap
    cfg = env["resolver"].effective(1001, cat)
    gaps = active_filter_gaps(cfg, "video", {})
    assert "duration" in gaps, "active min_duration + absent metadata = gap"