"""3.10.1 regression tests.

Covers the four 3.10.1 fixes:
1. Albums are routed as content type "album" (not the first item's type), so a
   Topic with allow_album (and NOT allow_photo) actually matches albums.
2. ``allow_text`` policy field: plain-text/link posts are type "other" and are
   only routed when a policy explicitly allows text (conservative default).
3. PREVIEW == SEND in the processor: each destination's caption is rendered
   with the policy of the Topic that matched THAT destination (identical
   function/vars the preview endpoint shows).
4. Queue correlation dedup: an album group produces ONE queue task.
5. v10 -> v11 migration (allow_text column, additive, idempotent).
6. Forward-post to a Topic: server resolves (chat, forum reply_to); the sent
   message lands in the forum topic.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import sqlite3
import time
from datetime import datetime
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app.core import auth as authmod
from app.core import rules
from app.core.db import CURRENT_VERSION, Database
from app.core.events import EventLog
from app.core.posts import PostStore
from app.core.processor import VideoProcessor
from app.core.queue import Queue
from app.core.rules import RuleConfig, RuleResolver, caption_vars, evaluate
from app.core.topics import Topic, preview_caption, route_topics

# ===========================================================================
# 1. Rules / policy unit tests
# ===========================================================================

def test_rules_evaluate_album_type_uses_allow_album():
    cfg = RuleConfig(allow_album=True, allow_photo=False, allow_video=False)
    ok, reason = evaluate(cfg, rules.TYPE_ALBUM, {}, "фотоальбом")
    assert ok is True and reason is None
    # a photo-only policy must NOT match an album
    cfg2 = RuleConfig(allow_photo=True, allow_album=False)
    ok2, _ = evaluate(cfg2, rules.TYPE_ALBUM, {}, "")
    assert ok2 is False


def test_rules_evaluate_text_uses_allow_text_conservative_default():
    default = RuleConfig()  # allow_text defaults to False
    ok, reason = evaluate(default, rules.TYPE_OTHER, {}, "просто текст")
    assert ok is False
    cfg = RuleConfig(allow_text=True)
    ok2, reason2 = evaluate(cfg, rules.TYPE_OTHER, {}, "просто текст")
    assert ok2 is True and reason2 is None
    # allow_text must not leak into media types
    ok3, _ = evaluate(cfg, rules.TYPE_PHOTO, {}, "")
    assert ok3 is False


def test_row_partial_allow_text_nullable():
    """allow_text NULL (not set) must NOT appear as a set rule (stays default)."""
    from app.core.rules import _row_partial

    class _FakeRow:
        def __init__(self, d):
            self._d = d

        def keys(self):
            return list(self._d)

        def __getitem__(self, k):
            return self._d[k]

    def _row(**kw):
        base = {"allow_video": None, "allow_video_note": None,
                "allow_animation": None, "allow_photo": None,
                "allow_document": None, "allow_album": None,
                "min_duration": None, "max_duration": None, "min_size": None,
                "max_size": None, "min_resolution": None, "max_resolution": None,
                "include_keywords": None, "exclude_keywords": None,
                "keyword_mode": None, "caption_mode": None,
                "caption_template": None}
        base.update(kw)
        return _FakeRow(base)

    assert "allow_text" not in _row_partial(_row(allow_text=None))
    assert _row_partial(_row(allow_text=1))["allow_text"] is True
    # an explicit 0 is a *set* value (conservative) and must be propagated
    assert _row_partial(_row(allow_text=0))["allow_text"] is False


# ===========================================================================
# 2. Topic routing with the new content types
# ===========================================================================

def _topic(id=1, **kw):
    base = dict(id=id, name="T", enabled=True, chat_id=100, topic_id=None,
                priority=0, source_ids=[], category_ids=[],
                policy=RuleConfig())
    base.update(kw)
    return Topic(**base)


def test_route_topics_album_and_text_types():
    # explicit policies: each Topic allows exactly one content type
    album_t = _topic(id=1, chat_id=-1, policy=RuleConfig(
        allow_album=True, allow_video=False, allow_photo=False))
    photo_t = _topic(id=2, chat_id=-2, policy=RuleConfig(
        allow_photo=True, allow_video=False, allow_album=False))
    text_t = _topic(id=3, chat_id=-3, policy=RuleConfig(
        allow_text=True, allow_video=False, allow_album=False,
        allow_photo=False))
    topics = [album_t, photo_t, text_t]

    album_route = route_topics(topics, 10, None, rules.TYPE_ALBUM, {}, "")
    assert [r["chat_id"] for r in album_route if r["reason"] is None] == [-1]

    text_route = route_topics(topics, 10, None, rules.TYPE_OTHER, {}, "text")
    assert [r["chat_id"] for r in text_route if r["reason"] is None] == [-3]


def test_preview_caption_accepts_vars_dict():
    t = _topic(id=1, policy=RuleConfig(caption_mode="replace",
                                       caption_template="[T] {source_title}"))
    ctx = caption_vars(source_title="MyCh", source_username="mych",
                       date="01.01.2026", time="12:00", original_caption="orig",
                       category="", source_link="")
    assert preview_caption(t, "orig", vars_=ctx) == "[T] MyCh"
    # keyword style still works (lightweight preview endpoints)
    assert preview_caption(t, "orig", source_title="K") == "[T] K"


# ===========================================================================
# 3. v10 -> v11 migration
# ===========================================================================

def test_migration_v10_to_v11_adds_allow_text(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"))
    conn.row_factory = sqlite3.Row
    d = Database(conn)
    assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(CURRENT_VERSION)

    # a topic created before 3.10.1 must survive the migration intact
    d.insert_topic(name="Old", chat_id=-555, forum_topic_id=9,
                   policy={"allow_video": True})
    assert d.list_topics()[0].name == "Old"

    # simulate a pre-3.10.1 (v10) database: drop the new columns, pin version 10
    for tbl in ("source_settings", "category_settings", "topics"):
        conn.execute(f"ALTER TABLE {tbl} DROP COLUMN allow_text")
    conn.execute("UPDATE meta SET value='10' WHERE key='schema_version'")
    conn.commit()

    Database(conn)  # re-migrate
    v = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert v == str(CURRENT_VERSION)
    for tbl in ("source_settings", "category_settings", "topics"):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")]
        assert "allow_text" in cols, tbl
    t = d.list_topics()[0]
    assert t.name == "Old" and t.chat_id == -555 and t.topic_id == 9
    conn.close()


def test_migration_v11_idempotent(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db2.sqlite3"))
    conn.row_factory = sqlite3.Row
    d = Database(conn)
    Database(conn)
    assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(CURRENT_VERSION)
    conn.close()


# ===========================================================================
# 4. Queue correlation dedup (one task per album group)
# ===========================================================================

def test_queue_correlation_dedup_album(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "q.sqlite3"))
    conn.row_factory = sqlite3.Row
    d = Database(conn)
    q = Queue(conn)
    corr = "topics-album:1001:777"
    t1, created1 = q.enqueue(1001, 5, grouped_id=777, correlation=corr)
    t2, created2 = q.enqueue(1001, 6, grouped_id=777, correlation=corr)
    t3, created3 = q.enqueue(1001, 7, grouped_id=777, correlation=corr)
    assert created1 and not created2 and not created3
    assert t1 == t2 == t3
    assert len(q.list(limit=10)) == 1
    # a different group is a different task
    t4, created4 = q.enqueue(1001, 8, grouped_id=778,
                             correlation="topics-album:1001:778")
    assert created4 and t4 != t1
    conn.close()


# ===========================================================================
# 5. Processor: album type + per-Topic caption (PREVIEW == SEND)
# ===========================================================================

class _A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class CaptionSink:
    """Records (chat, reply_to, caption[, album]) per send."""

    def __init__(self):
        self.sent = []

    async def send_file(self, chat, media, *, caption, reply_to):
        self.sent.append({"chat": chat, "reply_to": reply_to, "caption": caption})
        return True

    async def send_album(self, chat, media, *, caption, reply_to):
        self.sent.append({"chat": chat, "reply_to": reply_to,
                          "caption": caption, "album": list(media)})
        return True


class _FakeClient:
    def __init__(self, msg):
        self.msg = msg

    async def get_messages(self, peer, ids):
        return self.msg


def _msg(duration=60, text="hello", **kw):
    base = dict(id=5, chat_id=1001, date=datetime(2026, 5, 12, 10, 30),
                text=text, media="media", grouped_id=None,
                video=_A(duration=duration, size=1000, w=1920, h=1080))
    base.update(kw)
    return _A(**base)


def _proc(db, sink):
    from app.core.posts import PostStore
    ev = EventLog(db.conn)
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1", source_info=lambda sid: ("Chan", "ch"),
        sink=sink, post_store=PostStore(db.conn),
        topics_provider=lambda: (db.get_routing_mode(), db.list_topics()))


def _run(proc, client, q):
    async def run():
        t = q.claim(limit=1)[0]
        return await proc.process(client, q, t)
    return asyncio.run(run())


def test_processor_album_routed_as_album_type(db):
    """3.10.1 fix: an album item is typed 'album', so allow_album (without
    allow_photo) matches — before the fix classify_media() returned the
    first item's own type ('photo') and the album was filtered."""
    db.set_routing_mode("topics")
    db.insert_topic(name="Albums", chat_id=-5001, forum_topic_id=11,
                    policy={"allow_album": True, "allow_photo": False,
                            "allow_video": False})
    # FR-03 P0: canonical composition stored (verify-against-store contract)
    from app.core.posts import PostStore as _PS
    _cmsgs = [_A(id=i, chat_id=1001, date=datetime(2026, 5, 12, 10, 30),
                 text="album", media=f"m{i}", grouped_id=777, video=None)
              for i in (5, 6)]
    _PS(db.conn).capture_album(source_id=1001, origin_chat=1001,
                               grouped_id=777, messages=_cmsgs)
    q = Queue(db.conn)
    q.enqueue(1001, 5, grouped_id=777)
    album = [_A(id=i, grouped_id=777, media=f"m{i}") for i in (5, 6)]
    anchor = _A(id=5, chat_id=1001, date=datetime(2026, 5, 12, 10, 30),
                text="album", media="m5", grouped_id=777,
                video=None)

    class C:
        async def get_messages(self, peer, ids=None):
            if isinstance(ids, range):
                return album
            return anchor

    sink = CaptionSink()
    st = _run(_proc(db, sink), C(), q)
    assert st == "succeeded"
    assert len(sink.sent) == 1
    assert sink.sent[0]["chat"] == -5001 and sink.sent[0]["reply_to"] == 11
    assert sink.sent[0]["album"] == ["m5", "m6"]


def test_processor_caption_per_topic_policy_preview_equals_send(db):
    """Each destination's caption is rendered with THAT Topic's policy using
    the same vars the preview endpoint shows."""
    db.set_routing_mode("topics")
    db.insert_topic(name="Kino", chat_id=-6001, forum_topic_id=1,
                    policy={"allow_video": True, "allow_photo": False,
                            "caption_mode": "replace",
                            "caption_template": "[KINO] {source_title} {date}"})
    db.insert_topic(name="Arx", chat_id=-6002, forum_topic_id=2,
                    policy={"allow_video": True, "allow_photo": False,
                            "caption_mode": "prepend",
                            "caption_template": "[ARX] {time}"})
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = CaptionSink()
    st = _run(_proc(db, sink), _FakeClient(_msg(text="оригинал")), q)
    assert st == "succeeded"

    by_chat = {s["chat"]: s for s in sink.sent}
    # expected captions == what preview_caption renders for each Topic
    ctx = caption_vars(source_title="Chan", source_username="ch",
                       date="12.05.2026", time="10:30",
                       original_caption="оригинал", category="C1",
                       source_link="https://t.me/ch")
    t1 = db.get_topic(1)
    t2 = db.get_topic(2)
    assert by_chat[-6001]["caption"] == preview_caption(t1, "оригинал", vars_=ctx)
    assert by_chat[-6002]["caption"] == preview_caption(t2, "оригинал", vars_=ctx)
    assert by_chat[-6001]["caption"] == "[KINO] Chan 12.05.2026"
    assert by_chat[-6002]["caption"] == "[ARX] 10:30\nоригинал"


def test_processor_text_post_routed_via_allow_text(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="Texts", chat_id=-7001, forum_topic_id=3,
                    policy={"allow_text": True, "allow_video": False,
                            "allow_photo": False})
    q = Queue(db.conn)
    q.enqueue(1001, 5, media_type="other")
    text_msg = _msg(text="ссылка и текст", media=None, video=None)
    sink = CaptionSink()
    st = _run(_proc(db, sink), _FakeClient(text_msg), q)
    assert st == "succeeded"
    assert sink.sent[0]["chat"] == -7001 and sink.sent[0]["reply_to"] == 3


def test_processor_text_post_filtered_without_allow_text(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="Videos", chat_id=-7002, forum_topic_id=3,
                    policy={"allow_video": True, "allow_photo": False})
    q = Queue(db.conn)
    q.enqueue(1001, 5, media_type="other")
    sink = CaptionSink()
    st = _run(_proc(db, sink), _FakeClient(_msg(text="только текст", media=None, video=None)), q)
    assert st == "filtered"
    assert sink.sent == []


# ===========================================================================
# 6. Forward-post to a Topic (HTTP)
# ===========================================================================

BOT = "TEST:BOT"
OWNER = 123


def init_data_for(bot_token: str = BOT, owner: int = OWNER, uid: int | None = None) -> str:
    uid = OWNER if uid is None else uid
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class _TgFake:
    def __init__(self):
        self.sends = []

    def is_connected(self):
        return True

    class _Peer:
        def __init__(s, ref):
            s.ref = ref

    class _Msg:
        def __init__(s, mid, media, text=""):
            s.id = mid
            s.media = media
            s.text = text

    async def get_entity(self, ref):
        return self._Peer(ref)

    async def get_message(self, chat, msg_id):
        return self._Msg(msg_id, media=object())

    async def get_messages(self, chat, ids=None):
        # Telethon >= 1.45 plural API (singular get_message was removed there).
        return [self._Msg(i, media=object()) for i in (ids or [])]

    async def get_input_entity(self, ref):
        return self._Peer(ref)

    async def __call__(self, request):
        # Raw TL request path (Telethon >= 1.44 forwards without reply_to kw).
        rid = getattr(request, "id", 1)
        reply = getattr(request, "reply_to", None)
        self.sends.append(("tl_forward", rid, reply))

        class R:
            def __init__(s2):
                s2.messages = [_TgFake._Msg(rid, media=object())]
        return R()

    async def send_file(self, chat, media, *, caption, reply_to=None, **kw):
        self.sends.append(("file", chat, media, caption, reply_to))

        class R:
            id = 900000 + len(self.sends)
        return R()

    async def send_message(self, chat, text, reply_to=None, **kw):
        self.sends.append(("message", chat, text, reply_to))

        class R:
            id = 910000 + len(self.sends)
        return R()

    async def forward_messages(self, dest, msgs, from_peer=None, reply_to=None):
        self.sends.append(("forward", dest, list(msgs), reply_to))
        return list(msgs)


class _M:
    def __init__(s, kind="text", caption="orig"):
        s.video = 1 if kind == "video" else None
        s.photo = 1 if kind == "photo" else None
        s.gif = False
        s.video_note = None
        s.document = None
        s.animation = None
        s.text = caption


def _seed_post(post_store, msg_id=5001, kind="text", caption="orig", source_id=100):
    return post_store.capture_single(source_id=source_id, origin_chat=-1000,
                                     origin_msg_id=msg_id, message=_M(kind, caption))


def H(uid=None):
    return {"X-Init-Data": init_data_for(uid=uid)}


def _env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    post_store = PostStore(conn)
    from app.core.accounts import AccountStore
    from app.core.password_auth import Access
    access = Access(conn)
    account_store = AccountStore(conn)
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)
    tg = _TgFake()
    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=tg, events=el,
                    queue=queue, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None,
                    post_store=post_store, access=access,
                    account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False,
                    target_chat=-999)
    return {"db": db, "conn": conn, "queue": queue, "posts": post_store,
            "tg": tg, "client": TestClient(app)}


def test_forward_post_to_forum_topic(tmp_path):
    env = _env(tmp_path)
    d, tg, c = env["db"], env["tg"], env["client"]
    tid = d.insert_topic(name="Forums", chat_id=-200, forum_topic_id=42,
                         policy={"allow_video": True})
    p = _seed_post(env["posts"], kind="video")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 0,
                     "dest_topic": tid, "mode": "original"}, headers=H())
    assert r.status_code == 200, r.text
    assert r.json()["topic_id"] == 42
    (op, dest, msgs, reply_to), = tg.sends
    assert op == "forward" and dest.ref == -200 and reply_to == 42
    # no phantom queue task: the forward is audit-only (3.10.1)
    assert len(env["queue"].list(limit=10)) == 0
    env["conn"].close()


def test_forward_post_to_topic_default_chat(tmp_path):
    """A Topic without explicit chat_id forwards to TARGET_CHAT (server-known)."""
    env = _env(tmp_path)
    d, tg, c = env["db"], env["tg"], env["client"]
    tid = d.insert_topic(name="Default", chat_id=None, forum_topic_id=7,
                         policy={"allow_video": True})
    p = _seed_post(env["posts"], kind="video")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 0,
                     "dest_topic": tid, "mode": "original"}, headers=H())
    assert r.status_code == 200, r.text
    (op, dest, msgs, reply_to), = tg.sends
    assert dest.ref == -999 and reply_to == 7  # -999 == target_chat passed in _env
    env["conn"].close()


def test_forward_post_custom_mode_to_topic(tmp_path):
    env = _env(tmp_path)
    d, tg, c = env["db"], env["tg"], env["client"]
    tid = d.insert_topic(name="Texts", chat_id=-300, forum_topic_id=9,
                         policy={"allow_text": True})
    p = _seed_post(env["posts"], kind="text", caption="описание поста")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 0,
                     "dest_topic": tid, "mode": "custom"}, headers=H())
    assert r.status_code == 200, r.text
    (op, dest, text, reply_to), = tg.sends
    assert op == "message" and dest.ref == -300 and reply_to == 9
    env["conn"].close()


def test_forward_post_topic_not_found_or_disabled(tmp_path):
    env = _env(tmp_path)
    d, c = env["db"], env["client"]
    p = _seed_post(env["posts"], kind="video")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 0,
                     "dest_topic": 999, "mode": "original"}, headers=H())
    assert r.status_code == 404
    tid = d.insert_topic(name="Off", chat_id=-400, forum_topic_id=1,
                         policy={"allow_video": True})
    assert d.update_topic(tid, enabled=False) is True
    r2 = c.post("/api/forward-post",
                json={"post_id": p.id, "dest_channel": 0,
                      "dest_topic": tid, "mode": "original"}, headers=H())
    assert r2.status_code == 409
    env["conn"].close()

# ===========================================================================
# 7. delivery_unknown observability + FR-01 history->post navigation
# ===========================================================================

def test_forward_custom_unknown_delivery_is_logged(tmp_path, caplog):
    import logging as _logging
    env = _env(tmp_path)
    tg, c = env["tg"], env["client"]

    async def _boom(dest, media, *, caption=None, reply_to=None, **kw):
        raise ConnectionError("connection reset")
    tg.send_file = _boom

    p = _seed_post(env["posts"], kind="video")
    caplog.clear()
    caplog.set_level(_logging.WARNING, logger="app.api.ops")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 777, "mode": "custom"},
               headers=H())
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["status"] == "delivery_unknown"
    joined = " | ".join(rec.getMessage() for rec in caplog.records)
    assert "delivery_unknown" in joined and "ConnectionError" in joined, joined
    env["conn"].close()


def test_forward_original_unknown_delivery_is_logged(tmp_path, caplog):
    import logging as _logging
    env = _env(tmp_path)
    tg, c = env["tg"], env["client"]

    async def _boom(dest, msgs, from_peer=None, reply_to=None):
        raise TimeoutError("rpc timeout")
    tg.forward_messages = _boom

    p = _seed_post(env["posts"], kind="text")
    caplog.clear()
    caplog.set_level(_logging.WARNING, logger="app.api.ops")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 777, "mode": "original"},
               headers=H())
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["status"] == "delivery_unknown"
    joined = " | ".join(rec.getMessage() for rec in caplog.records)
    assert "delivery_unknown" in joined and "TimeoutError" in joined, joined
    env["conn"].close()


def test_forward_video_works_with_plural_only_telethon(tmp_path):
    """3.10.1 closeout: Telethon >= 1.45 removed the singular client.get_message
    (production runs 1.45.0). The forward paths must fall back to the plural
    get_messages and succeed instead of surfacing as delivery_unknown."""
    env = _env(tmp_path)
    tg, c = env["tg"], env["client"]
    cls = type(tg)
    saved = cls.__dict__.get("get_message")
    if saved is not None:
        del cls.get_message  # simulate Telethon >= 1.45 (plural API only)
    try:
        p = _seed_post(env["posts"], kind="video")
        r = c.post("/api/forward-post",
                   json={"post_id": p.id, "dest_channel": 777, "mode": "custom"},
                   headers=H())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("ok") is True or body.get("status") not in (
            "delivery_unknown",), body
        # original mode (text) also goes through the same compatibility shim
        t = _seed_post(env["posts"], kind="text", msg_id=5002)
        r2 = c.post("/api/forward-post",
                    json={"post_id": t.id, "dest_channel": 777,
                          "mode": "original"}, headers=H())
        assert r2.status_code == 200, r2.text
        assert r2.json().get("status") != "delivery_unknown", r2.json()
    finally:
        if saved is not None:
            cls.get_message = saved
    env["conn"].close()


def test_forward_original_raw_tl_on_modern_telethon(tmp_path):
    """3.10.1 closeout: Telethon >= 1.44 removed reply_to from
    client.forward_messages. The original-mode forward must fall back to the
    raw ForwardMessagesRequest (which still supports reply_to, incl. forum
    topics) and report success with the topic targeted."""
    env = _env(tmp_path)
    tg, c = env["tg"], env["client"]
    cls = type(tg)
    saved = cls.__dict__.get("forward_messages")

    async def _modern(self, dest, msgs, from_peer=None):
        raise TypeError(
            "forward_messages() got an unexpected keyword argument 'reply_to'")
    cls.forward_messages = _modern  # signature has no reply_to -> raw path
    try:
        d = env["db"]
        tid = d.insert_topic(name="Forum", chat_id=-500, forum_topic_id=7,
                             policy={"allow_video": True})
        p = _seed_post(env["posts"], kind="video")
        r = c.post("/api/forward-post",
                   json={"post_id": p.id, "dest_channel": 0,
                         "dest_topic": tid, "mode": "original"}, headers=H())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("ok") is True and body.get("topic_id") == 7, body
        tl = [s for s in tg.sends if s and s[0] == "tl_forward"]
        assert len(tl) == 1
        _, rids, reply = tl[0]
        assert rids == [p.origin_msg_id]
        assert getattr(reply, "id", None) == 7  # forum topic targeted
    finally:
        if saved is not None:
            cls.forward_messages = saved
    env["conn"].close()


def test_events_expose_post_id_for_history_navigation(tmp_path):
    """/api/events enriches events that carry a queue_task_id with the task's
    post_id, so the History view can offer "Открыть пост" (FR-01). Events
    without a task (or tasks without a post) are left untouched."""
    env = _env(tmp_path)
    queue, c = env["queue"], env["client"]
    p = _seed_post(env["posts"], kind="video", source_id=500)
    tid, created = queue.enqueue(source_id=500, tg_msg_id=77, post_id=p.id)
    assert created
    r = c.get("/api/events", headers=H())
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "enqueue must emit a video.enqueued event"
    ev = next(x for x in items if x.get("queue_task_id") == tid)
    assert ev["post_id"] == p.id
    # an event without queue_task_id must not gain a post_id key from the join
    env["queue"].events.record("test.note", detail="no task link")
    r2 = c.get("/api/events", headers=H())
    bare = next(x for x in r2.json()["items"] if x.get("queue_task_id") is None)
    assert "post_id" not in bare
    env["conn"].close()


def test_events_enrichment_tolerates_missing_post(tmp_path):
    """Regression (prod 14.12.2026): queue tasks whose (source_id, tg_msg_id)
    has no matching post row (729/933 legacy rows in production) used to crash
    GET /api/events with 500: PostStore._row passed the None row straight to
    _hydrate -> TypeError: 'NoneType' object is not subscriptable.
    Enrichment must degrade to "no post link" and return 200."""
    env = _env(tmp_path)
    queue, c = env["queue"], env["client"]
    p = _seed_post(env["posts"], kind="video", source_id=500)
    tid_ok, _ = queue.enqueue(source_id=500, tg_msg_id=77, post_id=p.id)
    # orphaned legacy task: no post exists for these origin coordinates
    tid_orphan, _ = queue.enqueue(source_id=999, tg_msg_id=12345)
    r = c.get("/api/events", headers=H())
    assert r.status_code == 200, r.text
    by_task = {x.get("queue_task_id"): x for x in r.json()["items"]
               if x.get("queue_task_id")}
    assert by_task[tid_ok]["post_id"] == p.id
    assert by_task[tid_orphan].get("post_id") is None
    # the queue view uses the same enrichment path (defensive) — 200 as well
    rq = c.get("/api/queue", headers=H())
    assert rq.status_code == 200, rq.text
    rows = {x["id"]: x for x in rq.json()["items"]}
    assert rows[tid_orphan]["post_id"] is None
    assert rows[tid_ok]["post_id"] == p.id
    env["conn"].close()
