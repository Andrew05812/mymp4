"""HTTP API integration tests for the 3.7.0 feature set.

Real FastAPI app + TestClient + real DB + real auth. Covers: posts listing /
preview (with link + rendered caption), caption editing, post soft-delete, frame
regeneration guard, queue deletion (safe + refused), password-gated access
(status + verify + lockout), and multi-account CRUD + source filtering.
"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core import auth as authmod
from app.core.accounts import AccountStore
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue
from app.core.rules import RuleResolver

BOT = "TEST:BOT"
OWNER = 123


def init_data_for(bot_token: str = BOT, owner: int = OWNER, uid: int | None = None) -> str:
    uid = OWNER if uid is None else uid
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class FakeClient:
    def __init__(self):
        self.sends = []          # (op, media_or_text, caption)
        self._authorized = True

    # The real Telethon client exposes is_connected() synchronously, and the
    # forward endpoint calls it without await. Keep it sync to match.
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

    async def get_messages(self, chat, ids=None, limit=None):
        ids = list(ids) if ids else []
        return [self._Msg(i, media=object()) for i in ids]

    async def send_file(self, chat, media, *, caption, reply_to=None, **kw):
        self.sends.append(("file", media, caption))
        class R:
            id = 900000 + len(self.sends)
        return R()

    async def send_message(self, chat, text, **kw):
        self.sends.append(("message", text, text))
        class R:
            id = 910000 + len(self.sends)
        return R()

    async def download_media(self, file_id, file=None, **kw):
        # Write a tiny non-empty file so the media endpoint has real bytes to serve.
        if file:
            with open(file, "wb") as fh:
                fh.write(b"\xff\xd8\xff\xe0FAKEIMG\xff\xd9")  # minimal JPEG-ish
        return file

    async def forward_messages(self, dest, msgs, from_peer=None, reply_to=None):
        self.sends.append(("forward", msgs, None, reply_to))
        return list(msgs)


@pytest.fixture
def env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    post_store = PostStore(conn)
    access = Access(conn)
    account_store = AccountStore(conn)
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)
    tg = FakeClient()
    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=tg, events=el,
                    queue=queue, pause_store=None, rule_resolver=RuleResolver(conn),
                    source_cache=None, refresher=None,
                    post_store=post_store, access=access, account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield {"db": db, "conn": conn, "queue": queue, "posts": post_store,
           "access": access, "accounts": account_store, "tg": tg,
           "events": el, "app": app, "client": TestClient(app)}
    conn.close()


def H(uid=None):
    return {"X-Init-Data": init_data_for(uid=uid)}


# -- posts -----------------------------------------------------------------
def _seed_post(env, msg_id=5001, kind="video", caption="orig", source_id=100):
    class M:
        def __init__(s):
            s.video = 1 if kind == "video" else None
            s.photo = 1 if kind == "photo" else None
            s.gif = False; s.video_note = None; s.document = None; s.animation = None
            s.text = caption
    return env["posts"].capture_single(source_id=source_id, origin_chat=-1000,
                                       origin_msg_id=msg_id, message=M())


def test_list_posts_global_and_per_source(env):
    c = env["client"]
    _seed_post(env)
    # 3.9.0 / FR-09: source_id is now OPTIONAL -- no source_id returns the
    # GLOBAL catalog (all sources), count included.
    g = c.get("/api/posts", headers=H())
    assert g.status_code == 200 and g.json()["count"] >= 1
    # per-source filtering still works and partitions the global set
    r = c.get("/api/posts", params={"source_id": 100}, headers=H())
    assert r.status_code == 200 and r.json()["count"] == 1


def test_post_preview_has_link_and_caption(env):
    c = env["client"]
    p = _seed_post(env)
    r = c.get(f"/api/posts/{p.id}", headers=H())
    assert r.status_code == 200
    body = r.json()
    assert body["link"] is not None and body["rendered_caption"]["text"] == "orig"
    assert body["source"]["channel_id"] == 100


def test_edit_caption_roundtrip(env):
    c = env["client"]
    p = _seed_post(env)
    r = c.put(f"/api/posts/{p.id}/caption",
              json={"caption": "MY DESC", "mode": "replace"}, headers=H())
    assert r.status_code == 200
    pv = c.get(f"/api/posts/{p.id}", headers=H()).json()
    assert pv["rendered_caption"]["text"] == "MY DESC"


def test_delete_post_soft(env):
    c = env["client"]
    p = _seed_post(env)
    assert c.post(f"/api/posts/{p.id}/delete", headers=H()).status_code == 200
    # hidden from the source listing
    assert c.get("/api/posts", params={"source_id": 100}, headers=H()).json()["count"] == 0


def test_regen_frame_refused_for_photo(env):
    c = env["client"]
    p = _seed_post(env, kind="photo")
    r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
    assert r.status_code == 409  # not a single video


# -- queue deletion --------------------------------------------------------
def test_queue_delete_safe_and_refused(env):
    c = env["client"]
    q = env["queue"]
    q.enqueue(100, 1, media_type="video")
    q.enqueue(100, 2, media_type="video")
    tasks = q.list(limit=10)
    safe_id = tasks[0]["id"]
    risk_id = tasks[1]["id"]
    env["conn"].execute("UPDATE queue SET status='sending' WHERE id=?", (risk_id,))
    env["conn"].commit()
    # safe delete
    assert c.post(f"/api/queue/{safe_id}/delete", headers=H()).status_code == 200
    # risky without force -> 409
    r = c.post(f"/api/queue/{risk_id}/delete", headers=H())
    assert r.status_code == 409
    # risky with force -> ok
    assert c.post(f"/api/queue/{risk_id}/delete", params={"force": "true"}, headers=H()).status_code == 200


# -- password-gated access -------------------------------------------------
def test_auth_status_unauthenticated(env):
    c = env["client"]
    # No password configured -> password_configured False, open access.
    r = c.get("/api/auth/status", headers=H())
    assert r.status_code == 200
    body = r.json()
    assert body["authenticated"] is False
    assert body["password_configured"] is False
    env["access"].set_password("s3cret")
    assert c.get("/api/auth/status", headers=H()).json()["password_configured"] is True


def test_auth_verify_flow_and_lockout(env):
    c = env["client"]
    env["access"].set_password("s3cret")
    # 5 consecutive wrong attempts -> first lockout level (1 minute)
    for _ in range(5):
        r = c.post("/api/auth/verify", json={"password": "nope"}, headers=H())
        assert r.status_code == 200 and r.json()["ok"] is False
    assert c.get("/api/auth/status", headers=H()).json()["locked"] is True
    # correct -> still locked from the 5-streak within 60s
    r = c.post("/api/auth/verify", json={"password": "s3cret"},
               headers=H(), )
    assert r.json()["status"] == "locked"
    # simulate lockout expiry by advancing the stored lock
    env["conn"].execute("UPDATE access_attempts SET locked_until=0, fails=0")
    env["conn"].commit()
    r = c.post("/api/auth/verify", json={"password": "s3cret"}, headers=H())
    assert r.json()["ok"] is True and r.json()["status"] == "granted"
    assert c.get("/api/auth/status", headers=H()).json()["authenticated"] is True


def test_auth_verify_never_echoes_password(env):
    c = env["client"]
    env["access"].set_password("supersecretpw")
    r = c.post("/api/auth/verify", json={"password": "supersecretpw"}, headers=H())
    assert "supersecretpw" not in r.text


# -- multi-account ---------------------------------------------------------
def test_accounts_crud_and_filter(env):
    c = env["client"]
    acc = env["accounts"]
    db = env["db"]
    db.create_category("C", 1, 0)
    a1 = c.post("/api/accounts", json={"username": "@a"}, headers=H()).json()["id"]
    a2 = c.post("/api/accounts", json={"username": "@b"}, headers=H()).json()["id"]
    # assign sources
    db.conn.execute("INSERT INTO sources(channel_id, category_id) VALUES (1001, 1)")
    db.conn.execute("UPDATE sources SET account_id=? WHERE channel_id=1001", (a1,))
    db.conn.commit()
    listing = c.get("/api/accounts", headers=H()).json()["accounts"]
    by_id = {a["id"]: a for a in listing}
    assert by_id[a1]["source_count"] == 1
    # disable
    assert c.post(f"/api/accounts/{a1}/disable", headers=H()).status_code == 200
    assert by_id  # (state check via store)
    assert env["accounts"].get(a1)["status"] == "disabled"
    # remove a2 (no sources)
    assert c.post(f"/api/accounts/{a2}/remove", headers=H()).status_code == 200
    # primary cannot be removed
    assert c.post("/api/accounts/1/remove", headers=H()).status_code == 409


# -- auth_required blocks the API -----------------------------------------
def test_api_blocked_when_auth_required(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    db = Database(conn)
    el = EventLog(conn)
    access = Access(conn); access.set_password("pw")
    post_store = PostStore(conn)
    account_store = AccountStore(conn)
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER)
    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=FakeClient(), events=el,
                    queue=None, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None, post_store=post_store,
                    access=access, account_store=account_store, frame_dir=None,
                    auth_required=True)
    c = TestClient(app)
    # owner signed initData but NO access grant -> 403
    r = c.get("/api/posts", params={"source_id": 1}, headers=H())
    assert r.status_code == 403
    # grant access -> now allowed
    access.verify(OWNER, "pw")
    r = c.get("/api/posts", params={"source_id": 1}, headers=H())
    assert r.status_code == 200


# -- forwarding: original vs custom description (single renderer) -----------
def _album(env, msg_ids=(6001, 6002, 6003), caption="альбом"):
    class M:
        def __init__(s, mid):
            s.id = mid
            s.photo = object()
            s.video = None
            s.gif = False
            s.video_note = None
            s.document = None
            s.animation = None
            s.text = caption if mid == msg_ids[0] else ""
    return env["posts"].capture_album(
        source_id=100, origin_chat=-1000, grouped_id=777,
        messages=[M(i) for i in msg_ids])


def test_custom_forward_uses_preview_caption(env):
    """The caption sent in custom mode is EXACTLY the preview's rendered caption
    (single renderer: preview and send cannot diverge)."""
    c, posts = env["client"], env["posts"]
    p = _seed_post(env, msg_id=5101, kind="video", caption="оригинал")
    # user edits to 'replace' with a custom description
    posts.set_caption(p.id, caption="Моя новая подпись", mode="replace")
    # preview caption via the API
    preview = c.get(f"/api/posts/{p.id}", headers=H()).json()["rendered_caption"]["text"]
    # custom forward
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 55, "mode": "custom"},
               headers=H())
    assert r.status_code == 200 and r.json()["ok"] and r.json()["mode"] == "custom"
    (op, media, sent_caption), = env["tg"].sends
    assert op == "file"
    assert sent_caption == preview  # single renderer: identical
    assert sent_caption == "Моя новая подпись"


def test_custom_forward_album_sends_media_group(env):
    c, posts = env["client"], env["posts"]
    a = _album(env)
    posts.set_caption(a.id, caption="Описание альбома", mode="replace")
    r = c.post("/api/forward-post",
               json={"post_id": a.id, "dest_channel": 55, "mode": "custom"},
               headers=H())
    assert r.status_code == 200 and r.json()["ok"]
    (op, media, caption), = env["tg"].sends
    assert op == "file"
    assert isinstance(media, list) and len(media) == 3  # the 3 album items
    assert caption == "Описание альбома"


def test_custom_forward_text_sends_message(env):
    c, posts = env["client"], env["posts"]
    p = _seed_post(env, msg_id=5102, kind="text", caption="ссылка https://t.me/x")
    posts.set_caption(p.id, caption="текст поста", mode="replace")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 55, "mode": "custom"},
               headers=H())
    assert r.status_code == 200
    (op, text, _cap), = env["tg"].sends
    assert op == "message" and text == "текст поста"


def test_original_forward_preserves(env):
    """mode=original still uses a faithful forward (no re-rendered caption)."""
    c = env["client"]
    p = _seed_post(env, msg_id=5103, kind="video", caption="оригинал")
    posts = env["posts"]
    posts.set_caption(p.id, caption="заменено", mode="replace")
    r = c.post("/api/forward-post",
               json={"post_id": p.id, "dest_channel": 55, "mode": "original"},
               headers=H())
    assert r.status_code == 200 and r.json()["mode"] == "original"
    (op, _msgs, _cap, reply_to), = env["tg"].sends
    assert op == "forward" and reply_to is None


# -- real media (thumbnails) -----------------------------------------------
def test_media_endpoint_serves_real_bytes(env):
    """When the client can download, /media serves the real asset bytes (cached)."""
    c, posts = env["client"], env["posts"]

    class Media:
        id = "AQADreal-photo-fileid"
        size = 42

    class M:
        photo = Media()
        video = None; gif = False; video_note = None; document = None
        animation = None; text = ""
    p = posts.capture_single(source_id=100, origin_chat=-1000, origin_msg_id=7001,
                             message=M(), account_id=None)
    assert p.items and p.items[0]["file_id"] == "AQADreal-photo-fileid"
    r = c.get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200
    assert len(r.content) > 0  # real bytes (the fake JPEG)
    # second request is served from cache (still 200, same bytes)
    r2 = c.get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r2.status_code == 200 and r2.content == r.content


def test_media_endpoint_404_without_file_id(env):
    """A post with no real file_id (e.g. pure text) -> clean 404, not an error."""
    c = env["client"]
    p = _seed_post(env, msg_id=7002, kind="text", caption="no media here")
    r = c.get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 404


# -- 3.13.0 T1.2: caption_mode lexicon validation -----------------------------
# The 3.10 topic form offered none/original/template; the rules engine only
# understands keep/replace/prepend/append/remove (anything else silently fell
# through to "keep"). The API must reject the wrong lexicon with 422.

def test_topic_caption_mode_accepts_server_lexicon(env):
    r = env["client"].post("/api/topics", headers=H(), json={
        "name": "LexOk", "chat_id": -9001, "caption_mode": "replace",
        "caption_template": "{source_title}"})
    assert r.status_code == 200


def test_topic_caption_mode_rejects_wrong_lexicon(env):
    for bad in ("none", "original", "template"):
        r = env["client"].post("/api/topics", headers=H(), json={
            "name": f"LexBad{bad}", "chat_id": -9002,
            "caption_mode": bad})
        assert r.status_code == 422, bad


def test_rules_caption_mode_rejects_wrong_lexicon(env):
    cid = env["db"].create_category("LexCat", topic_id=5, min_seconds=0)
    r = env["client"].put(f"/api/rules/category/{cid}", headers=H(),
                          json={"caption_mode": "original"})
    assert r.status_code == 422
    r2 = env["client"].put(f"/api/rules/category/{cid}", headers=H(),
                           json={"caption_mode": "prepend",
                                 "caption_template": "X"})
    assert r2.status_code == 200


# -- 3.13.0 T2.6: manual-forward ledger (duplicate protection + history) ----

def test_forward_original_twice_is_blocked(env):
    post = _seed_post(env, msg_id=6001, kind="video")
    r1 = env["client"].post("/api/forward-post", headers=H(), json={
        "post_id": post.id, "dest_channel": -2001, "mode": "original"})
    assert r1.status_code == 200 and r1.json()["ok"] is True
    # same post to the same destination in the same mode -> 409
    r2 = env["client"].post("/api/forward-post", headers=H(), json={
        "post_id": post.id, "dest_channel": -2001, "mode": "original"})
    assert r2.status_code == 409
    assert "already" in r2.json()["detail"]
    # a different destination is not blocked
    r3 = env["client"].post("/api/forward-post", headers=H(), json={
        "post_id": post.id, "dest_channel": -2002, "mode": "original"})
    assert r3.status_code == 200
    # explicit allow_duplicate is allowed; the ledger row is updated, not doubled
    r4 = env["client"].post("/api/forward-post", headers=H(), json={
        "post_id": post.id, "dest_channel": -2001, "mode": "original",
        "allow_duplicate": True})
    assert r4.status_code == 200
    rows = env["conn"].execute(
        "SELECT * FROM forwarded WHERE source_id=? AND origin_msg_id=?",
        (post.source_id, post.origin_msg_id)).fetchall()
    assert len([r for r in rows if r["dest_chat"] == -2001]) == 1
    assert len([r for r in rows if r["dest_chat"] == -2002]) == 1


def test_forward_history_endpoint(env):
    post = _seed_post(env, msg_id=6002, kind="video")
    r = env["client"].post("/api/forward-post", headers=H(), json={
        "post_id": post.id, "dest_channel": -2003, "mode": "original"})
    assert r.status_code == 200
    g = env["client"].get(f"/api/posts/{post.id}/forwarded", headers=H())
    assert g.status_code == 200
    items = g.json()["items"]
    assert len(items) == 1
    assert items[0]["dest_chat"] == -2003
    assert items[0]["mode"] == "original"
    # unknown post -> 404
    g2 = env["client"].get("/api/posts/999999/forwarded", headers=H())
    assert g2.status_code == 404


def test_forward_check_reports_existing_duplicates(env):
    post = _seed_post(env, msg_id=6003, kind="video")
    other = _seed_post(env, msg_id=6004, kind="video")
    env["client"].post("/api/forward-post", headers=H(), json={
        "post_id": post.id, "dest_channel": -2004, "mode": "original"})
    r = env["client"].post("/api/forward-check", headers=H(), json={
        "post_ids": [post.id, other.id], "dest_channel": -2004,
        "mode": "original"})
    assert r.status_code == 200
    dups = r.json()["duplicates"]
    assert [d["post_id"] for d in dups] == [post.id]
    # a different destination is clean
    r2 = env["client"].post("/api/forward-check", headers=H(), json={
        "post_ids": [post.id], "dest_channel": -2005, "mode": "original"})
    assert r2.json()["duplicates"] == []
    # mode is part of the destination identity
    r3 = env["client"].post("/api/forward-check", headers=H(), json={
        "post_ids": [post.id], "dest_channel": -2004, "mode": "custom"})
    assert r3.json()["duplicates"] == []


# -- 3.13.0 T1.1: preview == send for post descriptions ----------------------
# A non-explicit post's preview shows what AUTO-SEND will deliver (the rules
# rendering); an explicit post shows the operator's text; reset returns to
# the rules. The original caption (caption_original) survives edits.

def test_post_preview_reflects_rules_for_non_explicit(env):
    post = _seed_post(env, msg_id=6101, kind="video", caption="orig")
    res = RuleResolver(env["conn"])
    res.save_source_rules(post.source_id, {"caption_mode": "append",
                                           "caption_template": "(src)"})
    g = env["client"].get(f"/api/posts/{post.id}", headers=H())
    assert g.status_code == 200
    assert g.json()["rendered_caption"]["text"] == "orig\n(src)"


def test_post_preview_uses_explicit_caption_and_reset(env):
    post = _seed_post(env, msg_id=6102, kind="video", caption="orig")
    res = RuleResolver(env["conn"])
    res.save_source_rules(post.source_id, {"caption_mode": "append",
                                           "caption_template": "(src)"})
    r = env["client"].put(f"/api/posts/{post.id}/caption", headers=H(),
                          json={"caption": "MY CAP", "mode": "replace"})
    assert r.status_code == 200
    j = env["client"].get(f"/api/posts/{post.id}", headers=H()).json()
    assert j["rendered_caption"]["text"] == "MY CAP"
    assert j["caption_explicit"] == 1
    assert j["caption_original"] == "orig"
    # reset to rules: the preview returns to the rules rendering
    r2 = env["client"].put(f"/api/posts/{post.id}/caption", headers=H(),
                           json={"caption": "orig", "mode": "keep",
                                 "reset_to_rules": True})
    assert r2.status_code == 200
    j2 = env["client"].get(f"/api/posts/{post.id}", headers=H()).json()
    assert j2["rendered_caption"]["text"] == "orig\n(src)"
    assert j2["caption_explicit"] == 0
    assert j2["caption_original"] == "orig"


# -- 3.13.0 T5 (FR-11): multi-account completeness ---------------------------

class _EnumDialog:
    def __init__(s, cid, name, username=None):
        s.id = cid
        s.name = name
        s.is_user = False
        s.is_group = False
        s.is_channel = True
        class _E:
            pass
        s.entity = _E()
        s.entity.username = username
        s.entity.participants_count = 1


class _EnumClient:
    """A minimal 'Telethon' client exposing iter_dialogs (source import)."""

    def __init__(s, dialogs=(), fail=None):
        s._dialogs = list(dialogs)
        s.fail = fail
        s.is_connected_v = True

    def is_connected(self):
        return True

    async def iter_dialogs(s, limit=None):
        if s.fail:
            raise s.fail
        for d in s._dialogs:
            yield d


class _FakeAccountManager:
    def __init__(s, clients):
        s.clients = dict(clients)
        s.requests = []

    def client_for(s, account_id):
        s.requests.append(account_id)
        c = s.clients.get(account_id)
        if c is None:
            raise RuntimeError(f"account {account_id} is not connected")
        return c


MANAGER = {}  # env-indexed manager registry for assertions


def _env_with_manager(env, clients, tg_client=None, frame_dir=None):
    """A second app over the SAME db/conn with a fake account manager (the
    refresh/media endpoints read the manager from the register_ops closure,
    so it must be bound at build_app time)."""
    import threading
    from app.api import build_app
    from app.core import auth as authmod
    mgr = _FakeAccountManager(clients)
    app2 = build_app(
        database=env["db"],
        auth=authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                  max_age_seconds=3600),
        tg_client=tg_client if tg_client is not None else env["tg"],
        events=env["events"], queue=env["queue"],
        pause_store=None, rule_resolver=RuleResolver(env["conn"]),
        source_cache=None, refresher=None, post_store=env["posts"],
        access=env["access"], account_store=env["accounts"],
        account_manager=mgr, frame_dir=frame_dir, auth_required=False,
        db_lock=threading.RLock())
    from fastapi.testclient import TestClient
    env["client2"] = TestClient(app2)
    env["mgr"] = mgr
    return mgr


def test_accounts_refresh_imports_sources(env):
    """T5.1: POST /api/accounts/{id}/refresh merges the account's dialogs
    into the unified catalog (new -> owned by the account; known -> deduped).
    """
    a2 = env["accounts"].add(username="u2", user_id=11)
    d1 = _EnumDialog(501, "Ch One", "ch1")
    d2 = _EnumDialog(502, "Ch Two", "ch2")
    mgr = _env_with_manager(env, {a2: _EnumClient([d1, d2])})
    r = env["client2"].post(f"/api/accounts/{a2}/refresh", headers=H())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2 and body["added"] == 2 and body["existing"] == 0
    assert mgr.requests == [a2]  # its own client, not the primary's
    srcs = env["db"].all_sources()
    assert srcs[501]["account_id"] == a2
    assert srcs[502]["account_id"] == a2
    # dedup: re-running imports nothing new
    r2 = env["client2"].post(f"/api/accounts/{a2}/refresh", headers=H())
    assert r2.status_code == 200
    assert r2.json()["added"] == 0 and r2.json()["existing"] == 2


def test_accounts_refresh_unconnected_is_502(env):
    a2 = env["accounts"].add(username="u3", user_id=12)
    _env_with_manager(env, {})  # no client for a2
    r = env["client2"].post(f"/api/accounts/{a2}/refresh", headers=H())
    assert r.status_code == 502
    assert "not connected" in r.json()["detail"]


def test_accounts_refresh_unknown_account_404(env):
    _env_with_manager(env, {})
    r = env["client2"].post("/api/accounts/999/refresh", headers=H())
    assert r.status_code == 404


def test_accounts_refresh_enumeration_error_502(env):
    a2 = env["accounts"].add(username="u4", user_id=13)
    _env_with_manager(env, {a2: _EnumClient(fail=OSError("boom"))})
    r = env["client2"].post(f"/api/accounts/{a2}/refresh", headers=H())
    assert r.status_code == 502
    assert "enumeration failed" in r.json()["detail"]
    assert "boom" not in r.text  # no exception text leaks


# -- 3.13.0 T5.2: account-aware media resolution -----------------------------

class _MediaClient:
    """A fake account client that CAN (or cannot) see + download a message."""

    def __init__(s, see=(), data=b"\xff\xd8\xff\xe0FAKEIMG2\xff\xd9",
                 resolve_error=None, download_error=None):
        s.sees = set(see)          # (chat, msg_id) it can resolve
        s.data = data
        s.resolve_error = resolve_error
        s.download_error = download_error
        s.downloads = []           # file_ids downloaded

    def is_connected(self):
        return True

    async def get_messages(s, chat, ids=None, limit=None):
        if s.resolve_error is not None:
            raise s.resolve_error
        for i in (ids or []):
            if (chat, i) in s.sees:
                class M:
                    id = i
                    media = None
                    text = ""
                return [M()]
        return []

    async def download_media(s, file_id, file=None, **kw):
        if s.download_error is not None:
            raise s.download_error
        s.downloads.append(file_id)
        if file:
            with open(file, "wb") as fh:
                fh.write(s.data)
        return file


def _photo_post(env, msg_id, *, account_id=None):
    class Media:
        id = "AQADmedia-fileid"
        size = 42
    class M:
        photo = Media()
        video = None; gif = False; video_note = None; document = None
        animation = None; text = ""
    return env["posts"].capture_single(source_id=100, origin_chat=-1000,
                                       origin_msg_id=msg_id, message=M(),
                                       account_id=account_id)


def test_media_resolves_via_secondary_account(env, tmp_path):
    """A post captured by account 2 whose PRIMARY cannot see the message is
    served through account 2's client (its own resolution + download)."""
    a2 = env["accounts"].add(username="u2", user_id=11)
    primary = _MediaClient()  # sees nothing
    secondary = _MediaClient(see=[(-1000, 8001)])
    _env_with_manager(env, {a2: secondary}, tg_client=primary,
                      frame_dir=tmp_path / "frames")
    p = _photo_post(env, 8001, account_id=a2)
    r = env["client2"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200, r.text
    # the bytes were downloaded through the SECONDARY client (the target is
    # the resolved Message object — the only reliable Telethon input)
    assert len(secondary.downloads) == 1
    assert primary.downloads == []
    # every manager request was for the secondary (the primary is not a
    # manager account; the capture account is tried first)
    assert env["mgr"].requests and set(env["mgr"].requests) == {a2}


def test_media_falls_back_to_primary(env, tmp_path):
    """A post captured by an account that is NOT connected (removed/paused):
    the resolver falls through to the primary, which serves the bytes — the
    fallback is seamless for the client."""
    a2 = env["accounts"].add(username="u2", user_id=11)
    primary = _MediaClient(see=[(-1000, 8002)])
    # the capture account lost access to the channel: Telethon raises when
    # resolving the chat (NOT an empty result — that would mean the message
    # is deleted server-side, i.e. gone for everyone, a 410).
    broken = _MediaClient(resolve_error=PermissionError("no access to channel"))
    _env_with_manager(env, {a2: broken}, tg_client=primary,
                      frame_dir=tmp_path / "frames")
    p = _photo_post(env, 8002, account_id=a2)
    r = env["client2"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 200, r.text
    assert len(primary.downloads) == 1
    assert broken.downloads == []
    assert set(env["mgr"].requests) == {a2}  # tried the capture account first


def test_media_502_with_reasons_when_no_account_can_resolve(env, tmp_path):
    """All candidates fail -> an honest 502 naming every tried account and
    why (operator-visible, no secrets)."""
    a2 = env["accounts"].add(username="u2", user_id=11)
    primary = _MediaClient(resolve_error=OSError("primary net down"))
    secondary = _MediaClient(resolve_error=OSError("secondary net down"))
    _env_with_manager(env, {a2: secondary}, tg_client=primary,
                      frame_dir=tmp_path / "frames")
    p = _photo_post(env, 8003, account_id=a2)
    r = env["client2"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert f"account {a2}" in detail and "account 1" in detail
    assert "OSError" in detail
    assert "net down" not in detail  # no exception message leaks


def test_media_source_gone_is_410_even_with_fallback(env, tmp_path):
    """A message deleted in Telegram is gone for EVERY account: the first
    candidate's SourceGone propagates as 410 (no point trying the rest)."""
    a2 = env["accounts"].add(username="u2", user_id=11)

    class GoneClient(_MediaClient):
        async def get_messages(s, chat, ids=None, limit=None):
            return []  # _resolve_message raises SourceGone on empty

    _env_with_manager(env, {a2: GoneClient()}, tg_client=GoneClient(),
                      frame_dir=tmp_path / "frames")
    p = _photo_post(env, 8004, account_id=a2)
    r = env["client2"].get(f"/api/posts/{p.id}/media?pos=1", headers=H())
    assert r.status_code == 410


# ---------------------------------------------------------------------------
# 3.13.0 T6.3: manual frame regeneration is serial per post (409 on overlap).
# ---------------------------------------------------------------------------

def test_regen_frame_parallel_guard(env, monkeypatch):
    """The first POST starts the (slow) regeneration; a second concurrent
    POST gets 409; after the first finishes the button works again."""
    import concurrent.futures
    import threading
    from app.core import frames as framesmod
    from fastapi.testclient import TestClient
    posts = env["posts"]

    class Media:
        id = "AQADvideo"
        size = 42

    class M:
        video = Media()
        photo = None
        gif = False
        video_note = None
        document = None
        animation = None
        text = ""
    p = posts.capture_single(source_id=100, origin_chat=-1000,
                             origin_msg_id=9001, message=M())

    started = threading.Event()
    release = threading.Event()

    def slow_regen(video_path, *, out_dir, post_id, **kw):
        started.set()
        release.wait(5)
        import pathlib
        out = pathlib.Path(out_dir) / (str(post_id) + ".jpg")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"NEWFRAME"
                        + bytes([0xFF, 0xD9]))

        class R:
            path = out
            at_seconds = 1.0
        return R

    monkeypatch.setattr(framesmod, "regenerate_frame", slow_regen)

    env["app"].user_middleware  # noqa - just to prove the app is there
    url = f"/api/posts/{p.id}/regenerate-frame"
    # 3.15.5: regeneration runs as a background task; a context-managed
    # TestClient keeps ONE event loop alive across requests (a bare
    # TestClient kills the task when the request's portal shuts down).
    with TestClient(env["app"]) as c:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            f = ex.submit(c.post, url, headers=H())
            assert started.wait(5), "the first regeneration never started"
            second = c.post(url, headers=H())
            assert second.status_code == 409
            release.set()
            first = f.result(20)
        # the endpoint is async — it returns 200 {started: true} at once;
        # completion is observed through /frame-status.
        assert first.status_code == 200
        assert first.json().get("started") is True
        st = {"state": "idle"}
        for _ in range(400):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
        # after completion a fresh regeneration is allowed again
        third = c.post(url, headers=H())
        assert third.status_code == 200


# ---------------------------------------------------------------------------
# 3.13.0 T1.4: /api/rules/preview uses REAL dates (no more 12.05.2026 hardcode).
# ---------------------------------------------------------------------------

def test_rules_preview_real_dates(env):
    """{date}/{time} come from the caller (route-preview passes post.ts);
    the default is the REAL current time — never the fake 12.05.2026."""
    import time
    r = env["client"].post("/api/rules/preview", headers=H(), json={
        "caption_mode": "replace",
        "caption_template": "{date} {time}",
        "original": "x"})
    assert r.status_code == 200
    assert "12.05.2026" not in r.json()["preview"]
    today = time.strftime("%d.%m.%Y")
    assert today in r.json()["preview"]

    r2 = env["client"].post("/api/rules/preview", headers=H(), json={
        "caption_mode": "replace", "caption_template": "{date}",
        "original": "x", "date": "01.02.2030"})
    assert r2.json()["preview"] == "01.02.2030"


# ---------------------------------------------------------------------------
# 3.13.0 T10.3: post deletion is honest about its active queue tasks.
# ---------------------------------------------------------------------------

def test_post_delete_with_active_queue_tasks(env):
    """GET /api/posts/{id}/queue-tasks lists the post's active tasks; the
    delete with cancel_tasks=True cancels the pending/retry_wait ones and
    reports the count (the UI's 'отменить задачи и удалить')."""
    posts = env["posts"]
    q = env["queue"]

    class Media:
        id = "AQADx"
        size = 10

    class M:
        video = Media()
        photo = None
        gif = False
        video_note = None
        document = None
        animation = None
        text = ""
    p = posts.capture_single(source_id=100, origin_chat=-1000,
                             origin_msg_id=7770, message=M())
    t1 = q.enqueue(source_id=100, tg_msg_id=7770, post_id=p.id)[0]
    t2 = q.enqueue(source_id=100, tg_msg_id=7771, post_id=p.id)[0]
    env["conn"].execute(
        "UPDATE queue SET status=? WHERE id=?", ("retry_wait", t2))
    env["conn"].commit()

    c = env["client"]
    r = c.get(f"/api/posts/{p.id}/queue-tasks", headers=H())
    assert r.status_code == 200
    ids = sorted(t["id"] for t in r.json()["items"])
    assert ids == sorted([t1, t2])

    # the old client shape (POST with no body) still works
    r2 = c.post(f"/api/posts/{p.id}/delete", headers=H(), json={})
    assert r2.status_code == 200
    assert r2.json()["cancelled_tasks"] == 0
    # and the explicit form cancels BOTH pending and retry_wait
    p2 = posts.capture_single(source_id=100, origin_chat=-1000,
                              origin_msg_id=7772, message=M())
    q.enqueue(source_id=100, tg_msg_id=7773, post_id=p2.id)
    r3 = c.post(f"/api/posts/{p2.id}/delete", headers=H(),
                json={"cancel_tasks": True})
    assert r3.status_code == 200
    assert r3.json()["cancelled_tasks"] == 1
    row = env["conn"].execute(
        "SELECT status FROM queue WHERE post_id=?", (p2.id,)).fetchone()
    assert row["status"] == "cancelled"


# ---------------------------------------------------------------------------
# 3.13.0 T7.1/T7.2: per-Topic activity + error history (token in detail).
# ---------------------------------------------------------------------------

def test_topic_activity_and_errors(env):
    """Deliveries/failures/unknowns carry the [dest_topic=<id>] token; the
    activity endpoint groups them per Topic (topic 1 never matches 12)."""
    from app.core import topics as topics_mod
    db = env["db"]
    tid = db.insert_topic(
        name="ACT", enabled=True, chat_id=-9001, forum_topic_id=7, priority=0)
    tid12 = db.insert_topic(
        name="ACT12", enabled=True, chat_id=-9002, forum_topic_id=7, priority=0)
    events = env["events"]

    # a delivery to THIS topic (processor-style token)
    events.record("video.delivered", source_id=1, tg_msg_id=5,
                  dest_chat=-9001, status="delivered",
                  detail="[dest_topic=" + str(tid) + "; forum=7]")
    # a delivery to the OTHER topic (must NOT appear here)
    events.record("video.delivered", source_id=1, tg_msg_id=6,
                  dest_chat=-9002, status="delivered",
                  detail="[dest_topic=" + str(tid12) + "; forum=7]")
    # a failure and a delivery_unknown tagged with this topic
    events.record("video.retry", source_id=1, tg_msg_id=7, status="retry",
                  error="boom", detail="[dest_topic=" + str(tid) + "]")
    events.record("video.retry", source_id=1, tg_msg_id=8,
                  status="delivery_unknown",
                  error="unconfirmed",
                  detail="[dest_topic=" + str(tid) + "]")

    c = env["client"]
    r = c.get(f"/api/topics/{tid}/activity", headers=H())
    assert r.status_code == 200
    j = r.json()
    assert j["delivered_count"] == 1
    assert j["unknown_count"] == 1
    assert j["error_count"] == 1
    assert j["recent_delivered"][0]["tg_msg_id"] == 5
    assert len(j["recent_errors"]) == 2

    # the sibling topic sees only its own row
    r12 = c.get(f"/api/topics/{tid12}/activity", headers=H())
    assert r12.json()["delivered_count"] == 1
    assert r12.json()["recent_delivered"][0]["tg_msg_id"] == 6

    # the processor's _emit produces the token for queue events too
    from app.core import processor as proc
    q = env["queue"]
    from app.core.events import Ev

    class FakeEvents:
        def __init__(self):
            self.calls = []

        def record(self, etype, **kw):
            self.calls.append((etype, kw))
    fe = FakeEvents()
    vp = proc.VideoProcessor(
        resolver=None, is_sent=lambda *a: False, mark_sent=lambda *a: None,
        events=fe, target_chat=-1,
        category_of=lambda sid: None, category_topic=lambda cid: None,
        category_name=lambda cid: "", source_info=lambda sid: ("C", "c"),
        sink=None, post_store=None)
    vp._emit(Ev.VIDEO_RETRY, source_id=1, tg_msg_id=9, queue_task_id=1,
             status="retry", error="e", dest_topic_id=tid)
    etype, kw = fe.calls[0]
    assert kw["detail"] == "[dest_topic=" + str(tid) + "]"
    kw2 = dict(kw)
    fe.calls.clear()
    vp._emit(Ev.VIDEO_DELIVERED, source_id=1, tg_msg_id=10, queue_task_id=1,
             status="delivered", dest_chat=-9001, dest_topic_id=tid,
             dest_forum=7)
    _, kw2 = fe.calls[0]
    assert kw2["detail"] == "[dest_topic=" + str(tid) + "; forum=7]"
    assert "dest_topic_id" not in kw2 and "dest_forum" not in kw2


# -- FR-05 (product-completion): server-rendered caption preview -------------
def test_caption_preview_renders_via_send_mechanism(env):
    c = env["client"]
    p = _seed_post(env, msg_id=5101, caption="orig", kind="photo")
    # replace mode: the draft text IS the deliverable caption
    r = c.post(f"/api/posts/{p.id}/caption-preview",
               json={"caption": "NEW DESC", "mode": "replace"}, headers=H())
    assert r.status_code == 200
    body = r.json()
    assert body["rendered"]["text"] == "NEW DESC"
    # media post -> Telegram's 1024 media caption limit, honestly reported
    assert body["rendered"]["limit"] == 1024
    assert body["over_limit"] is False
    # preview must NOT persist anything
    assert c.get(f"/api/posts/{p.id}", headers=H()).json()["caption"] == "orig"


def test_caption_preview_template_and_limits(env):
    c = env["client"]
    p = _seed_post(env, msg_id=5102, caption="base", kind="photo")
    r = c.post(f"/api/posts/{p.id}/caption-preview",
               json={"caption": "{source_title}!", "mode": "replace",
                     "template": "{source_title}!"}, headers=H())
    assert r.status_code == 200
    # over-limit draft (media post, 1024): truncated + flagged, limit reported
    r = c.post(f"/api/posts/{p.id}/caption-preview",
               json={"caption": "x" * 5000, "mode": "replace"}, headers=H())
    body = r.json()
    assert body["over_limit"] is True
    assert body["rendered"]["limit"] == 1024
    assert len(body["rendered"]["text"]) == 1024


def test_caption_preview_append_mode_keeps_original(env):
    c = env["client"]
    p = _seed_post(env, msg_id=5103, caption="base text", kind="photo")
    # API contract (same body the editor sends): `caption` is the ORIGINAL
    # text kept intact; the appended part rides in `template`.
    r = c.post(f"/api/posts/{p.id}/caption-preview",
               json={"caption": "base text", "mode": "append", "template": "tail"},
               headers=H())
    assert r.status_code == 200
    assert r.json()["rendered"]["text"] == "base text\ntail"


def test_caption_preview_404(env):
    c = env["client"]
    r = c.post("/api/posts/999999/caption-preview",
               json={"caption": "x", "mode": "replace"}, headers=H())
    assert r.status_code == 404


def test_route_preview_legacy_and_topics_verdicts(env):
    """FR-06 (product-completion): the route-preview endpoint reports the
    PLANNED route through the real engine for BOTH modes — legacy (target
    chat + rules.evaluate verdict) and topics (matching Topics + rejected
    reasons). The client never derives a route itself."""
    c = env["client"]
    p = _seed_post(env, kind="video")
    # legacy (default): target chat + compatibility verdict
    r = c.post("/api/topics/route-preview", json={"post_id": p.id}, headers=H())
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["routing_mode"] == "legacy"
    assert d["target_chat"] is None  # build_app default; honest "не определён"
    leg = d["legacy"]
    assert leg["allowed"] is True and leg["reason"] is None  # default rules allow video
    # topics mode: one matching topic + one rejected by type filter
    env["db"].set_routing_mode("topics")
    t1 = env["db"].insert_topic(name="Vid", chat_id=-200, forum_topic_id=5,
                                policy={"allow_video": True})
    t2 = env["db"].insert_topic(name="NoVid", chat_id=-300, forum_topic_id=6,
                                policy={"allow_video": False})
    r2 = c.post("/api/topics/route-preview", json={"post_id": p.id}, headers=H())
    d2 = r2.json()
    assert d2["routing_mode"] == "topics"
    allowed = [x for x in d2["route"] if x["reason"] is None]
    rejected = [x for x in d2["route"] if x["reason"] is not None]
    assert [x["topic_id"] for x in allowed] == [t1]
    assert len(rejected) == 1 and rejected[0]["topic_id"] == t2
    assert d2["topic_names"][str(t1)] == "Vid"
    # disable the matching topic -> NO route, honestly reported
    env["db"].update_topic(t1, enabled=False)
    d3 = c.post("/api/topics/route-preview", json={"post_id": p.id},
                headers=H()).json()
    allowed3 = [x for x in d3["route"] if x["reason"] is None]
    assert allowed3 == []  # route undefined — UI must say so


def test_regen_frame_accepts_exact_seconds(env, monkeypatch):
    """3.15.6: the owner may pin the frame moment («цифра разброса кадра по
    времени»); the endpoint forwards at_seconds and random stays the default."""
    import time
    from app.core import frames as framesmod
    from fastapi.testclient import TestClient
    posts = env["posts"]

    class Media61:
        id = "AQADvideo61"
        size = 42

    class M61:
        video = Media61()
        photo = None
        gif = False
        video_note = None
        document = None
        animation = None
        text = "orig"
    p = posts.capture_single(source_id=100, origin_chat=-1000,
                             origin_msg_id=6101, message=M61())
    captured = {}

    def fake_regen(video_path, *, out_dir, post_id, at_seconds=None,
                   avoid_seconds=None, **kw):
        captured["at_seconds"] = at_seconds
        import pathlib
        out = pathlib.Path(out_dir) / f"frame-{post_id}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"F" + bytes([0xFF, 0xD9]))

        chosen = at_seconds if at_seconds is not None else 7.0

        class R:
            pass
        R.path = out
        R.at_seconds = chosen
        return R

    monkeypatch.setattr(framesmod, "regenerate_frame", fake_regen)
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(),
                   json={"at_seconds": 12.5})
        assert r.status_code == 200 and r.json()["started"] is True
        st = {"state": "idle"}
        for _ in range(400):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
    assert captured["at_seconds"] == 12.5
    # random default: no body -> at_seconds=None forwarded, server picks
    captured.clear()
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(), json={})
        assert r.status_code == 200
        for _ in range(400):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
    assert captured["at_seconds"] is None
