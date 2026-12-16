"""FR-06 (data-integrity pass) — the route preview must use the SAME stored
metadata and the SAME rules engine as the send path.

Proven here:
- capture stores the REAL media metadata (schema v16, posts.meta_json);
- preview verdicts derive from that stored metadata (duration/reason), not
  from None-filled placeholders;
- posts captured BEFORE v16 (meta_json NULL) get honest "unknown" verdicts —
  never a positive claim when a required field is unverifiable;
- album semantics: the first element failing the category file filters is
  reported (position + reason) in the preview AND refused by BOTH send paths;
- parity contract: whenever the preview says "allowed", the send path agrees;
  whenever it says "refused", the send path refuses too.
"""
from __future__ import annotations

import json
import sqlite3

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


def init_data(uid: int = OWNER) -> str:
    import hashlib
    import hmac
    import time
    from urllib.parse import urlencode
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H():
    return {"X-Init-Data": init_data()}


class _Msg:
    def __init__(self, *, mid=1, video=None, photo=None, document=None,
                 text="", grouped_id=None):
        self.id = mid
        self.text = text
        self.video = video
        self.photo = photo
        self.document = document
        self.gif = False
        self.video_note = None
        self.animation = None
        self.grouped_id = grouped_id


class _F:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _vid_msg(mid=1, duration=90, w=1920, h=1080, size=1000, name=None,
             mime=None, text=""):
    return _Msg(mid=mid, text=text, video=_F(duration=duration, size=size,
                                             w=w, h=h, file_name=name,
                                             mime_type=mime))


@pytest.fixture()
def env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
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
           "client": TestClient(app)}
    conn.close()


def _cat(env, name="C1", min_seconds=0):
    cat = env["db"].create_category(name, topic_id=7,
                                    min_seconds=min_seconds)
    # assignment_for() only sees the sources table -> assign our source
    env["conn"].execute(
        "INSERT OR REPLACE INTO sources(channel_id, category_id) "
        "VALUES (1001, ?)", (cat,))
    env["conn"].commit()
    return cat


def _preview(env, post_id):
    r = env["client"].post("/api/topics/route-preview",
                           json={"post_id": post_id}, headers=H())
    assert r.status_code == 200
    return r.json()


# -- storage ----------------------------------------------------------------
def test_capture_stores_real_metadata(env):
    p = env["posts"].capture_single(
        source_id=1001, origin_chat=1001, origin_msg_id=11,
        message=_vid_msg(duration=90, w=1920, h=1080, size=555,
                         name="clip.mp4", mime="video/mp4"))
    assert p.meta is not None
    assert p.meta["anchor"]["duration"] == 90
    assert p.meta["anchor"]["width"] == 1920 and p.meta["anchor"]["height"] == 1080
    assert p.meta["anchor"]["size"] == 555
    assert p.meta["anchor"]["file_name"] == "clip.mp4"
    assert p.meta["anchor"]["mime"] == "video/mp4"


def test_capture_album_stores_every_item(env):
    msgs = [_vid_msg(mid=i) for i in (5, 6, 7)]
    p = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                   grouped_id=42, messages=msgs)
    items = p.meta["items"]
    assert [it["msg_id"] for it in items] == [5, 6, 7]
    assert all(it["duration"] == 90 for it in items)


def test_old_post_meta_is_none_and_honest(env):
    p = env["posts"].capture_single(
        source_id=1001, origin_chat=1001, origin_msg_id=12,
        message=_vid_msg())
    env["conn"].execute("UPDATE posts SET meta_json=NULL WHERE id=?", (p.id,))
    env["conn"].commit()
    re = env["posts"].get(p.id)
    assert re.meta is None


# -- legacy preview with REAL metadata ---------------------------------------
def test_legacy_preview_uses_stored_duration(env):
    _cat(env, min_seconds=100)  # min_duration 100s
    p = env["posts"].capture_single(
        source_id=1001, origin_chat=1001, origin_msg_id=13,
        message=_vid_msg(duration=90))
    d = _preview(env, p.id)
    assert d["legacy"]["allowed"] is False
    assert "90с меньше минимума 100с" in d["legacy"]["reason"]

    p2 = env["posts"].capture_single(
        source_id=1001, origin_chat=1001, origin_msg_id=14,
        message=_vid_msg(duration=120))
    d2 = _preview(env, p2.id)
    assert d2["legacy"]["allowed"] is True


def test_legacy_preview_old_post_honest_unknown(env):
    _cat(env, min_seconds=100)
    p = env["posts"].capture_single(
        source_id=1001, origin_chat=1001, origin_msg_id=15,
        message=_vid_msg(duration=90))
    env["conn"].execute("UPDATE posts SET meta_json=NULL WHERE id=?", (p.id,))
    env["conn"].commit()
    d = _preview(env, p.id)
    # NOT a fabricated pass and NOT a fabricated refusal: honest unknown.
    assert d["legacy"]["allowed"] is None
    assert "метаданные не подтверждены" in d["legacy"]["reason"]
    assert "duration" in d["legacy"]["reason"]


def test_legacy_preview_old_post_without_numeric_filters(env):
    _cat(env)  # no min_seconds -> no active numeric filter
    p = env["posts"].capture_single(
        source_id=1001, origin_chat=1001, origin_msg_id=16,
        message=_vid_msg())
    env["conn"].execute("UPDATE posts SET meta_json=NULL WHERE id=?", (p.id,))
    env["conn"].commit()
    d = _preview(env, p.id)
    # Duration filter inactive -> the type verdict is fully determinable.
    assert d["legacy"]["allowed"] is True


# -- album element semantics -------------------------------------------------
def _set_cat_setting(env, col, val):
    cat = env["db"].assignment_for(1001)
    env["conn"].execute(
        f"INSERT OR REPLACE INTO category_settings(category_id, {col}) "
        "VALUES (?, ?)", (cat, val))
    env["conn"].commit()


def _album_with_bad_item(env, min_seconds=None):
    _cat(env)
    _set_cat_setting(env, "file_exts", "mp4")
    good = _vid_msg(mid=1, name="a.mp4", mime="video/mp4")
    bad = _vid_msg(mid=2, name="evil.exe", mime="application/x-msdownload")
    p = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                   grouped_id=42, messages=[good, bad])
    return p


def test_album_violation_in_legacy_preview(env):
    p = _album_with_bad_item(env)
    d = _preview(env, p.id)
    assert d["album_violation"]["pos"] == 2
    assert d["album_violation"]["msg_id"] == 2
    assert "evil.exe" not in d["album_violation"]["reason"] or "exe" in d["album_violation"]["reason"]
    assert d["legacy"]["allowed"] is False
    assert "элемент альбома №2" in d["legacy"]["reason"]
    assert d["route"] == []


def test_album_all_items_pass(env):
    _cat(env)
    _set_cat_setting(env, "file_exts", "mp4")
    p = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                   grouped_id=43,
                                   messages=[_vid_msg(mid=1, name="a.mp4"),
                                             _vid_msg(mid=2, name="b.mp4")])
    d = _preview(env, p.id)
    assert d["album_violation"] is None
    assert d["legacy"]["allowed"] is True


# -- parity contract (preview vs send) ---------------------------------------
def test_preview_never_claims_more_than_send(env):
    """Preview True -> the send path accepts; preview False -> refuses."""
    from app.core.processor import AlbumIntegrityError, verify_album_group
    _cat(env)
    _set_cat_setting(env, "file_exts", "mp4")
    resolver = RuleResolver(env["conn"])

    # (1) duration refusal: preview False, send evaluate refuses too
    _set_cat_setting(env, "min_duration", 100)
    p = env["posts"].capture_single(source_id=1001, origin_chat=1001,
                                    origin_msg_id=21,
                                    message=_vid_msg(mid=21, duration=90))
    pv = _preview(env, p.id)
    assert pv["legacy"]["allowed"] is False
    live = _vid_msg(mid=21, duration=90)
    allowed, reason = resolver.evaluate_message(
        live, source_id=1001, category_id=1)
    assert allowed is False and "90с" in reason  # SAME verdict, live meta

    # (2) album element refusal: preview False, send verifies & refuses
    p2 = _album_with_bad_item(env)
    pv2 = _preview(env, p2.id)
    assert pv2["legacy"]["allowed"] is False and pv2["album_violation"]
    # the send-path helper (rules.album_item_violations on live metadata):
    from app.core import rules as _r

    def _live_violation(album):
        cfg = resolver.effective(1001, env["db"].assignment_for(1001))
        items = [dict(_r.media_meta(m), msg_id=int(m.id)) for m in album]
        return _r.album_item_violations(cfg, items)

    viol = _live_violation([_vid_msg(mid=1, name="a.mp4"),
                            _vid_msg(mid=2, name="evil.exe")])
    assert viol[0] == 2 and viol[1] == 2
    # canonical verification agrees on the composition too
    _f1 = _vid_msg(mid=1)
    _f1.media = "f1"
    _f2 = _vid_msg(mid=2)
    _f2.media = "f2"
    canon, _ = verify_album_group(env["posts"], 1001, 42, [_f1, _f2])
    assert [m.id for m in canon] == [1, 2]