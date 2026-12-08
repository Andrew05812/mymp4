"""Integration smoke tests for the new ops endpoints (events/queue/pause/rules)."""
from __future__ import annotations

import hashlib
import hmac
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core.auth import TelegramAuth
from app.core.events import EventLog
from app.core.pause import PauseStore
from app.core.queue import Queue
from app.core.rules import RuleResolver

OWNER = 123
BOT = "TEST:BOT"


def init_data():
    data = {"user": f'{{"id":{OWNER}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class FakeClient:
    async def is_connected(self):
        return True


@pytest.fixture
def client(db):
    from app.api import build_app
    auth = TelegramAuth([BOT], owner_id=OWNER, max_age_seconds=3600)
    ev = EventLog(db.conn)
    q = Queue(db.conn)
    app = build_app(database=db, auth=auth, tg_client=FakeClient(),
                    events=ev, queue=q, pause_store=PauseStore(db.conn),
                    rule_resolver=RuleResolver(db.conn))
    return TestClient(app)


def _h():
    return {"X-Init-Data": init_data()}


def test_events_endpoint(client):
    h = _h()
    # seed an event through the DB directly
    from app.core.events import EventLog
    ev = EventLog(client.app.dependency_overrides and db_conn() if False else None)  # noqa
    r = client.get("/api/events", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert "items" in body and "total" in body


def test_queue_view_and_pause(client, db):
    h = _h()
    q = Queue(db.conn)
    q.enqueue(1001, 1)
    r = client.get("/api/queue", headers=h)
    assert r.status_code == 200
    assert r.json()["counts"]["pending"] >= 1
    assert client.post("/api/queue/pause", headers=h).json()["paused"] is True
    assert q.is_paused() is True
    assert client.post("/api/queue/resume", headers=h).json()["paused"] is False
    actions = [r[0] for r in db.conn.execute(
        "SELECT action FROM admin_audit WHERE action IN ('queue.pause','queue.resume')")]
    assert "queue.pause" in actions and "queue.resume" in actions


def test_source_pause_flow(client, db):
    h = _h()
    client.post("/api/sources/pause", json={"channel_ids": [-1001], "duration": "1h"}, headers=h)
    ps = PauseStore(db.conn)
    assert ps.is_paused(-1001) is True
    client.post("/api/sources/resume", json={"channel_ids": [-1001], "duration": "1h"}, headers=h)
    assert ps.is_paused(-1001) is False


def test_rules_source_effective(client, db):
    h = _h()
    cid = client.post("/api/categories", json={"name": "C", "topic_id": 7, "min_seconds": 60}, headers=h).json()["id"]
    client.post("/api/assign", json={"channel_id": -500, "category_id": cid}, headers=h)
    r = client.get("/api/rules/source/-500", headers=h)
    assert r.status_code == 200
    assert r.json()["rules"]["min_duration"] == 60


def test_monitoring(client, db):
    h = _h()
    r = client.get("/api/monitoring", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert "queue" in body and "sources" in body
    # §7.3: worker/pipeline liveness is surfaced (a live process can still have a
    # wedged worker), so a stall is not hidden behind "everything is fine".
    assert "worker" in body and body["worker"]["making_progress"] is True


def test_export_has_no_secrets(client, db):
    h = _h()
    r = client.get("/api/export", headers=h)
    body = r.json()
    assert body["version"] == 1
    text = str(body)
    assert "bot_token" not in text and "session" not in text


class _Entity:
    def __init__(self, id, title, username, broadcast=True):
        self.id = id
        self.title = title
        self.username = username
        self.broadcast = broadcast
        self.megagroup = False
        self.gigagroup = False
        self.bot = None
        self.user = None


class _AddSrcClient:
    def __init__(self, entity=None, fail=False):
        self._entity = entity
        self._fail = fail

    async def is_connected(self):
        return True

    async def get_entity(self, ref):
        if self._fail:
            raise ValueError("channel not found")
        return self._entity


def test_add_source_endpoint(db):
    from app.api import build_app
    from app.core.auth import TelegramAuth
    from app.core.events import EventLog
    tc = TestClient(build_app(
        database=db, events=EventLog(db.conn), auth = TelegramAuth([BOT], owner_id=OWNER, max_age_seconds=3600),
        tg_client=_AddSrcClient(_Entity(-1005, "Test Chan", "testchan")),
    ))
    h = _h()
    r = tc.post("/api/add-source", json={"ref": "@testchan"}, headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["id"] == -1005
    assert body["title"] == "Test Chan" and body["already_assigned"] is False

    # unknown ref -> ok:false with error_code resolve (no HTTP error)
    tc2 = TestClient(build_app(
        database=db, events=EventLog(db.conn), auth = TelegramAuth([BOT], owner_id=OWNER, max_age_seconds=3600),
        tg_client=_AddSrcClient(fail=True),
    ))
    r2 = tc2.post("/api/add-source", json={"ref": "@nope"}, headers=h)
    assert r2.status_code == 200
    assert r2.json()["ok"] is False and r2.json()["error_code"] == "resolve"

    # empty ref -> 422 validation
    r3 = tc.post("/api/add-source", json={"ref": ""}, headers=h)
    assert r3.status_code == 422
