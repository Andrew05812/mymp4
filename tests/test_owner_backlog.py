"""OWNER BACKLOG COMPLETION — remaining implementable items.

1. access_days is settable via the API (it was read-only even though the
   Mini App displayed it): owner-only POST /api/auth/access-days with
   range validation; the value drives new grants.
2. DELETE /api/topics/{id} refuses (409) while ACTIVE queue tasks would be
   routed by that topic — deleting it mid-flight silently changed the
   destination of tasks already waiting in the queue. Terminal/cancelled
   tasks never block; tasks outside the topic's scope never block.
"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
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
OTHER = 777


def _initdata(uid: int = OWNER) -> str:
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(),
                            hashlib.sha256).hexdigest()
    return urlencode(data)


H = {"X-Init-Data": _initdata()}
H_OTHER = {"X-Init-Data": _initdata(OTHER)}


@pytest.fixture()
def env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "backlog.sqlite3"),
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
    yield {"db": db, "conn": conn, "resolver": resolver, "queue": queue,
           "access": access, "client": TestClient(app), "tmp": tmp_path}
    conn.close()


# -- 1. access_days via the API ---------------------------------------------

def test_access_days_set_by_owner(env):
    c = env["client"]
    r = c.post("/api/auth/access-days", json={"days": 30}, headers=H)
    assert r.status_code == 200, r.text
    assert env["access"]._grant_days() == 30
    s = c.get("/api/auth/settings", headers=H)
    assert s.status_code == 200
    assert s.json()["access_days"] == 30


def test_access_days_range_validated(env):
    c = env["client"]
    for bad in (0, -1, 366, 10 ** 6):
        r = c.post("/api/auth/access-days", json={"days": bad}, headers=H)
        assert r.status_code == 400, (bad, r.status_code, r.text)
    # the default is untouched by rejected values
    assert env["access"]._grant_days() == 7


def test_access_days_new_grants_use_new_value(env):
    c = env["client"]
    assert c.post("/api/auth/access-days", json={"days": 30},
                  headers=H).status_code == 200
    env["access"].grant_without_password(555)
    row = env["conn"].execute(
        "SELECT expires_at FROM access WHERE user_id=555").fetchone()
    assert row is not None
    # a 30-day grant expires roughly 30 days out (allow a minute of slack)
    expected = time.time() + 30 * 86400
    assert abs(row["expires_at"] - expected) < 60


def test_access_days_non_owner_forbidden(env):
    r = env["client"].post("/api/auth/access-days", json={"days": 30},
                           headers=H_OTHER)
    assert r.status_code == 403


# -- 2. topic delete guard ---------------------------------------------------

def test_delete_topic_blocked_by_active_task(env):
    c = env["client"]
    tid = env["db"].insert_topic(name="Гард-топик")
    env["queue"].enqueue(1001, 11)          # pending, matches ANY topic
    r = c.delete(f"/api/topics/{tid}", headers=H)
    assert r.status_code == 409, r.text
    assert "1" in r.json()["detail"]        # the count is in the message
    # after the task is cancelled the delete succeeds
    row = env["conn"].execute(
        "SELECT id FROM queue WHERE source_id=1001").fetchone()
    env["queue"].cancel(int(row["id"]))
    r = c.delete(f"/api/topics/{tid}", headers=H)
    assert r.status_code == 200, r.text


def test_delete_topic_out_of_scope_task_does_not_block(env):
    c = env["client"]
    tid = env["db"].insert_topic(name="Узкий-топик", source_ids=[1001])
    env["queue"].enqueue(2002, 22)          # NOT in the topic's source scope
    r = c.delete(f"/api/topics/{tid}", headers=H)
    assert r.status_code == 200, r.text


def test_delete_topic_terminal_task_does_not_block(env):
    c = env["client"]
    tid = env["db"].insert_topic(name="Терминал-топик")
    env["queue"].enqueue(1001, 33)
    row = env["conn"].execute("SELECT id FROM queue").fetchone()
    env["conn"].execute("UPDATE queue SET status='cancelled' WHERE id=?",
                        (row["id"],))
    env["conn"].commit()
    r = c.delete(f"/api/topics/{tid}", headers=H)
    assert r.status_code == 200, r.text


def test_delete_topic_missing_404(env):
    r = env["client"].delete("/api/topics/999999", headers=H)
    assert r.status_code == 404