"""Category name uniqueness (D6 regression, iteration 3.5.2).

The category name is the user-facing identity in the Mini App (chips,
assignment dropdowns). Two categories with the same name (ignoring case and
surrounding whitespace) make UI selectors ambiguous, so the API rejects
duplicates on create and on rename with 409.
"""
from __future__ import annotations

import pytest

from fastapi.testclient import TestClient

from app.core import auth as authmod

from test_api import BOT, FakeClient, OWNER, init_data_for  # shared helpers, same pytest root

H = lambda: {"X-Init-Data": init_data_for()}


def make_client(db):
    from app.api import build_app
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER, max_age_seconds=3600)
    app = build_app(database=db, auth=auth, tg_client=FakeClient())
    return TestClient(app)


@pytest.fixture
def client(db):
    return make_client(db)



def test_create_duplicate_name_rejected(client) -> None:
    h = H()
    r1 = client.post("/api/categories", json={"name": "Кино", "topic_id": 101, "min_seconds": 0}, headers=h)
    assert r1.status_code == 200
    # exact duplicate
    r2 = client.post("/api/categories", json={"name": "Кино", "topic_id": 999, "min_seconds": 0}, headers=h)
    assert r2.status_code == 409
    assert "уже существует" in r2.json()["detail"]
    # case + whitespace variant
    r3 = client.post("/api/categories", json={"name": "  кино  ", "topic_id": 998, "min_seconds": 0}, headers=h)
    assert r3.status_code == 409
    # a genuinely different name still works
    r4 = client.post("/api/categories", json={"name": "Кино HD", "topic_id": 102, "min_seconds": 0}, headers=h)
    assert r4.status_code == 200


def test_rename_to_existing_name_rejected(client) -> None:
    h = H()
    a = client.post("/api/categories", json={"name": "Альфа", "topic_id": 1, "min_seconds": 0}, headers=h)
    b = client.post("/api/categories", json={"name": "Бета", "topic_id": 2, "min_seconds": 0}, headers=h)
    bid = b.json()["id"]
    r = client.put("/api/categories/%d" % bid, json={"name": "альфа", "topic_id": 2, "min_seconds": 0}, headers=h)
    assert r.status_code == 409
    names = sorted(c["name"] for c in client.get("/api/state", headers=h).json()["categories"])
    assert names == ["Альфа", "Бета"]


def test_rename_self_keeps_same_name(client) -> None:
    h = H()
    a = client.post("/api/categories", json={"name": "Соло", "topic_id": 5, "min_seconds": 0}, headers=h)
    aid = a.json()["id"]
    # same name, different topic/mins must NOT collide with itself
    r = client.put("/api/categories/%d" % aid, json={"name": "СОЛО ", "topic_id": 6, "min_seconds": 42}, headers=h)
    assert r.status_code == 200
    c = next(c for c in client.get("/api/state", headers=h).json()["categories"] if c["id"] == aid)
    assert c["name"] == "СОЛО" and c["topic_id"] == 6 and c["min_seconds"] == 42
