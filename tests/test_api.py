"""Tests for the HTTP API layer (FastAPI TestClient, real auth + tmp DB)."""
from __future__ import annotations

import hashlib
import hmac
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core import auth as authmod

BOT = "TEST:BOT"
OWNER = 123


def init_data_for(bot_token: str = BOT, owner: int = OWNER) -> str:
    data = {"user": f'{{"id":{owner}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class FakeClient:
    async def is_connected(self):
        return True


@pytest.fixture
def client(db):
    from app.api import build_app
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)
    app = build_app(database=db, auth=auth, tg_client=FakeClient())
    return TestClient(app)


def test_state_requires_auth(client) -> None:
    assert client.get("/api/state").status_code == 401


def test_state_returns_categories_and_sources(client) -> None:
    h = {"X-Init-Data": init_data_for()}
    r = client.get("/api/state", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert "categories" in body and "sources" in body
    assert "channels" not in body


def test_create_category_and_assign(client, db) -> None:
    h = {"X-Init-Data": init_data_for()}
    r = client.post("/api/categories", json={"name": "X", "topic_id": 7, "min_seconds": 30}, headers=h)
    assert r.status_code == 200
    cid = r.json()["id"]
    r = client.post("/api/assign", json={"channel_id": -1005, "category_id": cid}, headers=h)
    assert r.status_code == 200
    assert db.assignment_for(-1005) == cid


def test_assign_unknown_category_404(client) -> None:
    h = {"X-Init-Data": init_data_for()}
    r = client.post("/api/assign", json={"channel_id": -1005, "category_id": 999}, headers=h)
    assert r.status_code == 404


def test_bulk_assign_and_unassign(client, db) -> None:
    h = {"X-Init-Data": init_data_for()}
    cid = client.post("/api/categories", json={"name": "B", "topic_id": 1, "min_seconds": 30}, headers=h).json()["id"]
    r = client.post("/api/assign", json={"channel_ids": [-1001, -1002, -1003], "category_id": cid}, headers=h)
    assert r.status_code == 200
    assert db.assignment_for(-1002) == cid
    r = client.post("/api/assign", json={"channel_ids": [-1001, -1003], "category_id": None}, headers=h)
    assert r.status_code == 200
    assert db.assignment_for(-1001) is None
    assert db.assignment_for(-1002) == cid


def test_delete_category_removes_assignments(client, db) -> None:
    h = {"X-Init-Data": init_data_for()}
    cid = client.post("/api/categories", json={"name": "D", "topic_id": 2, "min_seconds": 30}, headers=h).json()["id"]
    client.post("/api/assign", json={"channel_id": -1009, "category_id": cid}, headers=h)
    r = client.delete(f"/api/categories/{cid}", headers=h)
    assert r.status_code == 200
    assert db.get_category(cid) is None
    assert db.assignment_for(-1009) is None


def test_openapi_not_exposed(client) -> None:
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_healthz_public_and_minimal(client) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert set(r.json().keys()) == {"status", "telegram_connected"}


def test_archive_and_restore_via_api(client, db) -> None:
    h = {"X-Init-Data": init_data_for()}
    # archive
    r = client.post("/api/archive", json={"channel_ids": [-1005], "archived": True}, headers=h)
    assert r.status_code == 200
    assert db.is_archived(-1005) is True
    # restore
    r = client.post("/api/archive", json={"channel_ids": [-1005], "archived": False}, headers=h)
    assert r.status_code == 200
    assert db.is_archived(-1005) is False


def test_archive_requires_auth(client) -> None:
    assert client.post("/api/archive", json={"channel_ids": [-1], "archived": True}).status_code == 401


def test_archive_empty_rejected(client) -> None:
    h = {"X-Init-Data": init_data_for()}
    assert client.post("/api/archive", json={"channel_ids": [], "archived": True}, headers=h).status_code == 400


def test_avatar_endpoint_requires_auth(client) -> None:
    # no auth header -> 401 (auth checked before avatar availability)
    assert client.get("/api/sources/-100123/avatar").status_code == 401


def test_refresh_endpoint_available_on_every_instance(db) -> None:
    """Regression: /api/refresh must be registered by build_app itself.

    It used to be added only to the production module-level app, so QA
    fixtures and other instances returned 404 while the frontend kept
    calling it on every refresh click.
    """
    from fastapi.testclient import TestClient
    from app.api import build_app

    calls = []

    async def fake_refresher() -> int:
        calls.append(1)
        return 7

    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)
    app = build_app(database=db, auth=auth, tg_client=FakeClient(),
                    refresher=fake_refresher)
    c = TestClient(app)
    h = {"X-Init-Data": init_data_for()}
    assert c.get("/api/refresh").status_code == 401
    r = c.get("/api/refresh", headers=h)
    assert r.status_code == 200
    assert r.json()["count"] == 7 and calls
    # Without an injected refresher the route reports 404 instead of crashing.
    app2 = build_app(database=db, auth=auth, tg_client=FakeClient())
    assert TestClient(app2).get("/api/refresh", headers=h).status_code == 404


def test_global_rules_roundtrip_keywords(db) -> None:
    """D7 regression: global keyword/caption fields must survive a
    PUT -> GET round trip (the UI relies on the GET to re-render the form,
    and the pipeline reads them through RuleResolver.effective())."""
    from app.api import build_app
    from app.core.events import EventLog
    from app.core.rules import RuleResolver
    AuthCls = getattr(authmod, "TelegramAuth")
    auth = AuthCls(BOT, owner_id=OWNER, max_age_seconds=3600)
    app = build_app(database=db, auth=auth, tg_client=FakeClient(),
                    events=EventLog(db.conn),
                    rule_resolver=RuleResolver(db.conn))
    c = TestClient(app)
    h = {"X-Init-Data": init_data_for()}
    r = c.put("/api/rules/global",
              json={"include_keywords": "qa-351",
                    "keyword_mode": "phrase",
                    "caption_mode": "prepend"},
              headers=h)
    assert r.status_code == 200
    got = c.get("/api/rules/global", headers=h).json()["rules"]
    assert got["include_keywords"] == "qa-351"
    assert got["keyword_mode"] == "phrase"
    assert got["caption_mode"] == "prepend"


def test_state_surfaces_readable_accounts(db) -> None:
    """FR-11 (product-completion): the unified catalog exposes the FULL
    source_accounts map per source, not only the assigned account."""
    h = {"X-Init-Data": init_data_for()}
    import time as _t
    for _a in (1, 2, 3):
        db.conn.execute("INSERT INTO accounts(username, created_at, is_primary) "
                        "VALUES(?, ?, 0)", (f"acc{_a}", _t.time()))
    db.conn.execute("INSERT INTO sources(channel_id, category_id, account_id) "
                    "VALUES(-100777, NULL, 2)")
    db.conn.execute("INSERT INTO source_accounts(channel_id, account_id, first_seen) "
                    "VALUES(-100777, 1, 1.0), (-100777, 2, 1.0), (-100777, 3, 1.0)")
    db.conn.commit()
    from app.api import build_app
    from app.core import auth as authmod2
    auth = authmod2.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)
    c = TestClient(build_app(database=db, auth=auth, tg_client=FakeClient()))
    r = c.get("/api/state", headers=h)
    assert r.status_code == 200
    src = next(s for s in r.json()["sources"] if s["id"] == -100777)
    assert src["readable_accounts"] == [1, 2, 3]
