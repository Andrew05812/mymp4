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
from app.core.pause import PauseStore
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
    pause_store = PauseStore(conn)
    auth = TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                        max_age_seconds=3600)
    resolver = RuleResolver(conn)

    class TgFake:
        def is_connected(self):
            return True

    from app.api import build_app
    app = build_app(database=db, auth=auth, tg_client=TgFake(), events=el,
                    queue=queue,
                    rule_resolver=resolver, source_cache=None,
                    refresher=None, post_store=posts, access=access,
                    account_store=account_store, pause_store=pause_store,
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield {"db": db, "conn": conn, "resolver": resolver, "queue": queue,
           "access": access, "client": TestClient(app), "tmp": tmp_path,
           "pause_store": pause_store}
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

# -- 3. QA owner-audit security fixes (3.15.1) -------------------------------

def test_export_never_carries_auth_material(env):
    from app.core import importexport
    from app.core.pause import PauseStore
    env["access"].set_password("Str0ngPass!123")
    env["db"].set_setting("auth.access_days", "30")
    env["db"].set_setting("rule.max_size", "100")
    data = importexport.export_json(env["db"], PauseStore(env["conn"]))
    keys = data["settings"]
    assert not any(k.startswith("auth.") for k in keys), keys
    assert not any(k.startswith("secret.") for k in keys), keys
    assert "rule.max_size" in keys           # legit config still exports


def test_import_never_writes_auth_material(env):
    from app.core import importexport
    from app.core.pause import PauseStore
    env["access"].set_password("Str0ngPass!123")
    before = env["access"]._stored_hash()
    env["db"].set_setting("auth.gate_enabled", "1")
    payload = importexport.export_json(env["db"], PauseStore(env["conn"]))
    # a crafted payload trying to swap the hash / flip the gate:
    payload["settings"]["auth.password_hash"] = "pbkdf2$fake$hash"
    payload["settings"]["auth.gate_enabled"] = "0"
    res = importexport.apply_import(env["db"], payload)
    assert res["errors"] == 0
    assert env["access"]._stored_hash() == before      # untouched
    assert env["db"].get_setting("auth.gate_enabled") == "1"


def test_export_and_import_are_owner_only(env):
    c = env["client"]
    r = c.get("/api/export", headers=H_OTHER)
    assert r.status_code == 403, r.text
    r = c.post("/api/import", json={"version": 1, "categories": [], "sources": []},
               headers=H_OTHER)
    assert r.status_code == 403, r.text
    # owner passes
    assert c.get("/api/export", headers=H).status_code == 200


def test_settings_validate_ranges(env):
    c = env["client"]
    r = c.put("/api/settings", json={"queue_max_parallel": 0}, headers=H)
    assert r.status_code in (400, 422), r.text
    r = c.put("/api/settings", json={"queue_max_parallel": 999}, headers=H)
    assert r.status_code in (400, 422), r.text
    r = c.put("/api/settings", json={"queue_max_parallel": 4}, headers=H)
    assert r.status_code == 200, r.text


def test_remove_account_validates_reassign_target(env):
    c = env["client"]
    aid = 2
    env["db"].conn.execute(
        "INSERT INTO accounts(id,username,status,created_at) VALUES(?, 'qa2','active',0)",
        (aid,))
    env["db"].conn.commit()
    r = c.post(f"/api/accounts/{aid}/remove", headers=H,
               params={"reassign_to": aid})
    assert r.status_code == 400, r.text          # self-target
    r = c.post(f"/api/accounts/{aid}/remove", headers=H,
               params={"reassign_to": 99999})
    assert r.status_code == 400, r.text          # missing target
    r = c.post("/api/accounts/99999/remove", headers=H)
    assert r.status_code == 404, r.text          # unknown account


def test_topic_delete_guard_counts_without_n_plus_one(env):
    # regression for the guard refactor: it still counts correctly when
    # multiple active tasks span categories (single all_assignments read).
    c = env["client"]
    tid = env["db"].insert_topic(name="Многоразовый-гард")
    cat = env["db"].create_category("К1", topic_id=7, min_seconds=0)
    env["db"].set_assignment(1001, cat)
    env["queue"].enqueue(1001, 51)
    env["queue"].enqueue(1002, 52)
    r = c.delete(f"/api/topics/{tid}", headers=H)
    assert r.status_code == 409, r.text
    assert "2" in r.json()["detail"]


def test_remove_primary_refused_before_disconnect(env):
    """QA verifier H.2: the primary account must be refused with 409 BEFORE
    any live disconnect — a failed removal must never tear the main session."""
    c = env["client"]
    r = c.post("/api/accounts/1/remove", headers=H)
    assert r.status_code == 409, r.text


def test_accounts_ui_remove_button_binding_exists():
    """QA verifier H.1 regression: the remove-button handler must declare its
    element (a previous edit dropped `var rm = ...` and ReferenceError'd the
    whole Accounts tab). Static guard on the source."""
    import pathlib
    src = pathlib.Path("static/ui-posts.js").read_text(encoding="utf-8")
    assert "var rm = node.querySelector('[data-act=\"remove\"]');" in src
    # and it is declared BEFORE the guarded use
    i_decl = src.index("var rm = node.querySelector")
    i_use = src.index("if (rm) rm.onclick")
    assert i_decl < i_use
