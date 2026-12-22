"""RULES TRI-STATE + TOPIC PATCH INTEGRITY (QA operator audit findings #1-#3).

Two defect classes closed, each verified through the REAL JSON API:

1. allow_link is a TRI-STATE setting (None/absent = "follow allow_text").
   The API must be able to STORE the unset state explicitly ("auto"), not
   only pin true/false — and must never let a rules save silently convert
   "auto" into false. Storage: global settings keep the "null" marker
   (read back by RuleResolver as None); source/category rows keep SQL NULL.
   Invalid values are a 400 client error.

2. PATCH /api/topics/{id} must (a) never 500 on a duplicate name — a
   conflict is a 409 exactly like on create; (b) respect PARTIAL bodies:
   fields the client did not send keep their current value instead of
   being silently overwritten with NULL (the silent filter-loss class).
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
    conn = sqlite3.connect(str(tmp_path / "tristate.sqlite3"),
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


# -- 1. global rules: the unset state is storable and round-trips -----------

def test_global_allow_link_auto_stores_null_marker_and_reads_back_none(env):
    r = env["client"].put("/api/rules/global", json={"allow_link": "auto"},
                          headers=H)
    assert r.status_code == 200, r.text
    row = env["conn"].execute(
        "SELECT value FROM settings WHERE key='rule.allow_link'").fetchone()
    assert row is not None and row["value"] == "null"
    # the resolver reads the marker back as the UNSET state
    assert env["resolver"].global_config().allow_link is None


def test_global_allow_link_true_false_still_pin_explicitly(env):
    r = env["client"].put("/api/rules/global", json={"allow_link": True},
                          headers=H)
    assert r.status_code == 200
    assert env["resolver"].global_config().allow_link is True
    r = env["client"].put("/api/rules/global", json={"allow_link": False},
                          headers=H)
    assert r.status_code == 200
    assert env["resolver"].global_config().allow_link is False


def test_global_allow_link_garbage_is_400(env):
    r = env["client"].put("/api/rules/global", json={"allow_link": "yes"},
                          headers=H)
    assert r.status_code == 400
    row = env["conn"].execute(
        "SELECT value FROM settings WHERE key='rule.allow_link'").fetchone()
    assert row is None  # nothing was stored


# -- 2. source rules: "auto" persists SQL NULL (follow allow_text) -----------

def test_source_allow_link_auto_persists_null(env):
    r = env["client"].put("/api/rules/source/1001",
                          json={"allow_link": "auto", "allow_text": True},
                          headers=H)
    assert r.status_code == 200, r.text
    row = env["conn"].execute(
        "SELECT allow_link, allow_text FROM source_settings "
        "WHERE source_id=1001").fetchone()
    assert row is not None
    assert row["allow_link"] is None      # UNSET, not 0
    assert row["allow_text"] == 1
    # effective config: allow_link unset -> the link gate follows allow_text
    cfg = env["resolver"].effective(1001, None)
    assert cfg.allow_link is None and cfg.allow_text is True


def test_source_allow_link_true_persists_one(env):
    r = env["client"].put("/api/rules/source/1001",
                          json={"allow_link": True}, headers=H)
    assert r.status_code == 200
    row = env["conn"].execute(
        "SELECT allow_link FROM source_settings WHERE source_id=1001"
    ).fetchone()
    assert row is not None and row["allow_link"] == 1


def test_source_allow_link_garbage_is_400(env):
    # a non-bool non-"auto" scalar is refused — 400 from the endpoint
    # validator (or 422 from pydantic before it); either way it is a client
    # error and nothing is stored.
    r = env["client"].put("/api/rules/source/1001",
                          json={"allow_link": 2}, headers=H)
    assert r.status_code in (400, 422)
    row = env["conn"].execute(
        "SELECT allow_link FROM source_settings WHERE source_id=1001"
    ).fetchone()
    assert row is None


# -- 3. topic PATCH: partial bodies never erase; duplicate name is 409 -------

def test_topic_patch_partial_body_keeps_unsent_policy_fields(env):
    tid = env["db"].insert_topic(
        name="Filter Topic", chat_id=-5001, forum_topic_id=11,
        policy={"allow_link": True, "allow_text": False,
                "file_exts": "mp4,mkv", "file_mimes": "video/*",
                "min_duration": 5})
    # a partial PATCH that touches ONLY the name must not touch anything else
    r = env["client"].patch(f"/api/topics/{tid}", json={"name": "Renamed"},
                            headers=H)
    assert r.status_code == 200, r.text
    t = env["client"].get(f"/api/topics/{tid}", headers=H).json()
    p = t["policy"]
    assert t["name"] == "Renamed"
    assert p["allow_link"] is True
    assert p["allow_text"] is False
    assert p["file_exts"] == "mp4,mkv"
    assert p["file_mimes"] == "video/*"
    assert p["min_duration"] == 5


def test_topic_patch_explicit_null_still_resets_to_unset(env):
    tid = env["db"].insert_topic(
        name="Reset Topic", chat_id=-5001, forum_topic_id=12,
        policy={"allow_link": True, "file_exts": "mp4"})
    # an EXPLICIT null in the body means "set to the unset state" — unlike
    # an ABSENT field, which keeps the current value.
    r = env["client"].patch(f"/api/topics/{tid}",
                            json={"allow_link": None, "file_exts": None},
                            headers=H)
    assert r.status_code == 200, r.text
    p = env["client"].get(f"/api/topics/{tid}", headers=H).json()["policy"]
    assert p["allow_link"] is None
    assert p["file_exts"] is None


def test_topic_patch_duplicate_name_is_409_not_500(env):
    env["db"].insert_topic(name="Alpha", chat_id=-5001, forum_topic_id=21)
    b = env["db"].insert_topic(name="Beta", chat_id=-5001, forum_topic_id=22)
    r = env["client"].patch(f"/api/topics/{b}", json={"name": "Alpha"},
                            headers=H)
    assert r.status_code == 409
    # renaming to one's own current name is NOT a conflict
    r = env["client"].patch(f"/api/topics/{b}", json={"name": "Beta"},
                            headers=H)
    assert r.status_code == 200


def test_topic_patch_empty_name_is_400_and_noop_body_is_noop(env):
    tid = env["db"].insert_topic(name="Gamma", chat_id=-5001,
                                 forum_topic_id=23, policy={"min_size": 99})
    r = env["client"].patch(f"/api/topics/{tid}", json={"name": "  "},
                            headers=H)
    assert r.status_code == 400
    r = env["client"].patch(f"/api/topics/{tid}", json={}, headers=H)
    assert r.status_code == 200
    t = env["client"].get(f"/api/topics/{tid}", headers=H).json()
    assert t["name"] == "Gamma" and t["policy"]["min_size"] == 99