"""RULES: CLEARING LIMITS (QA Mini-App-user audit defect #1).

The rules form always submits the FULL body, so an empty numeric field
means the user WANTS the limit cleared. Before this fix every explicit
null was dropped by the payload builder, the server answered «Правила
сохранены» while the old limit silently kept filtering — a user could
never lift a restriction they had set.

Contract after the fix (verified through the REAL JSON API):

* explicit null on a numeric/string/file column  -> stored as UNSET
  (global settings keep the "null" marker; source rows keep SQL NULL);
* fields NOT sent at all                          -> keep current value
  (partial API bodies stay safe);
* an entered 0 survives (the UI no longer drops it via `|| null`);
* boolean columns are NOT NULL in the schema and have no unset state:
  an explicit null there is skipped (unchanged), never stored as false.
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


def _initdata(uid: int = OWNER) -> str:
    data = {"user": f'{{"id":{uid}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(),
                            hashlib.sha256).hexdigest()
    return urlencode(data)


H = {"X-Init-Data": _initdata()}


@pytest.fixture()
def env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "clear.sqlite3"),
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
    yield {"db": db, "conn": conn, "resolver": resolver,
           "client": TestClient(app), "tmp": tmp_path}
    conn.close()


# -- global rules -----------------------------------------------------------

def test_global_clear_max_size_via_explicit_null(env):
    c = env["client"]
    r = c.put("/api/rules/global", json={"max_size": 100}, headers=H)
    assert r.status_code == 200, r.text
    assert env["resolver"].global_config().max_size == 100
    # the exact UI action: clear the field -> the form sends null
    r = c.put("/api/rules/global", json={"max_size": None}, headers=H)
    assert r.status_code == 200, r.text
    row = env["conn"].execute(
        "SELECT value FROM settings WHERE key='rule.max_size'").fetchone()
    assert row is not None and row["value"] == "null"
    assert env["resolver"].global_config().max_size is None


def test_global_partial_body_keeps_untouched_limits(env):
    c = env["client"]
    assert c.put("/api/rules/global", json={"max_size": 100},
                 headers=H).status_code == 200
    assert c.put("/api/rules/global", json={"min_size": 5},
                 headers=H).status_code == 200
    cfg = env["resolver"].global_config()
    assert cfg.max_size == 100   # NOT sent -> unchanged
    assert cfg.min_size == 5


def test_global_zero_limit_survives(env):
    r = env["client"].put("/api/rules/global", json={"min_duration": 0},
                          headers=H)
    assert r.status_code == 200, r.text
    assert env["resolver"].global_config().min_duration == 0


def test_global_bool_explicit_null_is_skipped_not_pinned_false(env):
    c = env["client"]
    assert c.put("/api/rules/global", json={"allow_video": True},
                 headers=H).status_code == 200
    r = c.put("/api/rules/global", json={"allow_video": None}, headers=H)
    assert r.status_code == 200, r.text
    assert env["resolver"].global_config().allow_video is True


# -- source rules ------------------------------------------------------------

def test_source_clear_numeric_limit_via_explicit_null(env):
    c = env["client"]
    r = c.put("/api/rules/source/1001", json={"max_size": 100}, headers=H)
    assert r.status_code == 200, r.text
    r = c.put("/api/rules/source/1001", json={"min_size": None}, headers=H)
    assert r.status_code == 200, r.text
    row = env["conn"].execute(
        "SELECT min_size, max_size FROM source_settings "
        "WHERE source_id=1001").fetchone()
    assert row is not None
    assert row["min_size"] is None   # explicit clear -> SQL NULL
    assert row["max_size"] == 100    # untouched


def test_source_partial_body_keeps_untouched_limits(env):
    c = env["client"]
    assert c.put("/api/rules/source/1001", json={"max_size": 100},
                 headers=H).status_code == 200
    assert c.put("/api/rules/source/1001", json={"min_size": 10},
                 headers=H).status_code == 200
    row = env["conn"].execute(
        "SELECT min_size, max_size FROM source_settings "
        "WHERE source_id=1001").fetchone()
    assert row["max_size"] == 100 and row["min_size"] == 10


def test_source_notnull_bool_explicit_null_is_skipped(env):
    c = env["client"]
    assert c.put("/api/rules/source/1001", json={"allow_video": True},
                 headers=H).status_code == 200
    r = c.put("/api/rules/source/1001", json={"allow_video": None},
              headers=H)
    assert r.status_code == 200, r.text
    row = env["conn"].execute(
        "SELECT allow_video FROM source_settings WHERE source_id=1001"
    ).fetchone()
    assert row["allow_video"] == 1   # unchanged, never silently 0


def test_source_nullable_text_allow_explicit_null_clears(env):
    c = env["client"]
    assert c.put("/api/rules/source/1001", json={"allow_text": False},
                 headers=H).status_code == 200
    r = c.put("/api/rules/source/1001", json={"allow_text": None},
              headers=H)
    assert r.status_code == 200, r.text
    row = env["conn"].execute(
        "SELECT allow_text FROM source_settings WHERE source_id=1001"
    ).fetchone()
    assert row["allow_text"] is None