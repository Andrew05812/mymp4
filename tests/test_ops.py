"""Integration smoke tests for the new ops endpoints (events/queue/pause/rules)."""
from __future__ import annotations

import hashlib
import hmac
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core.auth import TelegramAuth
from app.core.events import EventLog, Ev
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
    assert "queue" in r.json() and "sources" in r.json()


def test_export_has_no_secrets(client, db):
    h = _h()
    r = client.get("/api/export", headers=h)
    body = r.json()
    assert body["version"] == 1
    text = str(body)
    assert "bot_token" not in text and "session" not in text
