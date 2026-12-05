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
    async def is_connected(self):
        return True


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
    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=FakeClient(), events=el,
                    queue=queue, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None,
                    post_store=post_store, access=access, account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield {"db": db, "conn": conn, "queue": queue, "posts": post_store,
           "access": access, "accounts": account_store,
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


def test_list_posts_requires_source(env):
    c = env["client"]
    assert c.get("/api/posts", headers=H()).status_code == 400
    _seed_post(env)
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
    # wrong
    r = c.post("/api/auth/verify", json={"password": "nope"}, headers=H())
    assert r.status_code == 200 and r.json()["ok"] is False
    # locked now (60s)
    assert c.get("/api/auth/status", headers=H()).json()["locked"] is True
    # correct -> granted 7 days
    r = c.post("/api/auth/verify", json={"password": "s3cret"},
               headers=H(), )
    # still locked from the wrong attempt within 60s -> locked
    assert r.json()["status"] == "locked"
    # simulate lockout expiry by advancing the stored lock
    env["conn"].execute("UPDATE access_attempts SET locked_until=0")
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
