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

    async def send_file(self, chat, media, *, caption, reply_to=None):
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
           "client": TestClient(app)}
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
