"""3.7.3 — unified catalog robustness + manual source->account binding (§6).

Covers the two real gaps found in the 3.7.2 audit:
  * the catalog must show EVERY configured source (across all accounts), not
    just the ones the primary client currently enumerates -- no hidden sources;
  * a source can be (re)assigned to a specific account via the API (previously
    `set_source_account` was dead code with no route).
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

BOT = "111:tt"
OWNER = 777000


def init_data(uid: int | None = None) -> str:
    uid = OWNER if uid is None else uid
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class _NoClient:
    def is_connected(self):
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
    # source_cache is None: so the catalog is built purely from the configured
    # `sources` table (the "primary can't see it right now" case).
    app = build_app(database=db, auth=auth, tg_client=_NoClient(), events=el,
                    queue=queue, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None,
                    post_store=post_store, access=access, account_store=account_store,
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield {"db": db, "conn": conn, "accounts": account_store,
           "client": TestClient(app)}
    conn.close()


def H(uid=None):
    return {"X-Init-Data": init_data(uid=uid)}


def _seed_source(env, cid: int, title: str = "ch"):
    env["db"].create_category(title, topic_id=cid, min_seconds=30)
    cat = env["db"].list_categories()[-1]
    env["db"].set_assignment(cid, cat["id"])
    return cat["id"]


def test_all_sources_structure(env):
    _seed_source(env, 1001)
    _seed_source(env, 1002)
    rows = env["db"].all_sources()
    assert set(rows.keys()) == {1001, 1002}
    assert rows[1001]["account_id"] is None
    assert rows[1001]["category_id"] is not None


def test_state_shows_configured_sources_even_when_not_live(env):
    # No live cache -> a configured source must still appear (no hidden source),
    # flagged live=False, with its category + account binding.
    _seed_source(env, 2001)
    r = env["client"].get("/api/state", headers=H())
    assert r.status_code == 200
    srcs = {s["id"]: s for s in r.json()["sources"]}
    assert 2001 in srcs, "configured source is hidden from the catalog"
    assert srcs[2001]["live"] is False
    assert srcs[2001]["category_id"] is not None
    assert srcs[2001]["account_id"] is None


def test_source_set_account_bind_and_reassign(env):
    _seed_source(env, 3001)
    aid = env["accounts"].add(username="sec1", user_id=555)
    # bind to the secondary account
    r = env["client"].put("/api/sources/3001/account",
                          headers=H(), json={"account_id": aid})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert env["db"].all_sources()[3001]["account_id"] == aid
    # re-assign back to primary (None)
    r = env["client"].put("/api/sources/3001/account",
                          headers=H(), json={"account_id": None})
    assert r.status_code == 200
    assert env["db"].all_sources()[3001]["account_id"] is None
    # the catalog reflects the binding
    srcs = {s["id"]: s for s in env["client"].get("/api/state", headers=H()).json()["sources"]}
    env["client"].put("/api/sources/3001/account", headers=H(), json={"account_id": aid})
    srcs = {s["id"]: s for s in env["client"].get("/api/state", headers=H()).json()["sources"]}
    assert srcs[3001]["account_id"] == aid


def test_source_set_account_unknown_account(env):
    _seed_source(env, 4001)
    r = env["client"].put("/api/sources/4001/account",
                          headers=H(), json={"account_id": 99999})
    assert r.status_code == 404


def test_source_set_account_unconfigured(env):
    # A channel that is not in the configured catalog cannot be bound.
    r = env["client"].put("/api/sources/77777/account",
                          headers=H(), json={"account_id": 1})
    assert r.status_code == 404


def test_source_set_account_requires_auth():
    """Without a valid WebApp initData the route is not accessible."""
    import tempfile
    conn = sqlite3.connect(str(tempfile.mktemp(suffix=".sqlite3")))
    db = Database(conn)
    el = EventLog(conn)
    from app.api import build_app
    app = build_app(database=db, auth=authmod.TelegramAuth(bot_tokens=[BOT],
                                                           owner_id=OWNER),
                    tg_client=_NoClient(), events=el, queue=None,
                    pause_store=None, rule_resolver=None, source_cache=None,
                    refresher=None, post_store=None, access=None,
                    account_store=AccountStore(conn), frame_dir=None,
                    auth_required=False)
    c = TestClient(app)
    # no X-Init-Data header -> auth_dep raises 401
    r = c.put("/api/sources/1/account", json={"account_id": 1})
    assert r.status_code == 401
