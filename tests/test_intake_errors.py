"""Intake-error journal (FR-02, product-completion): store + API tests.

Covers:
* schema v14 is additive and creates `intake_errors` (meta.schema_version=14);
* IntakeErrorStore: record / dedup (occurrences++) / list / dismiss /
  mark_retried / open_count / record-never-raises;
* API: GET /api/intake-errors (auth), POST .../dismiss, POST .../retry with
  the honest 404/409 split and re-journal-on-failure semantics.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core import auth as authmod
from app.core.events import EventLog
from app.core.intake import (STAGE_CAPTURE, STAGE_ENQUEUE, IntakeErrorStore)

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


# -- migration --------------------------------------------------------------

def test_migration_v14_creates_intake_errors(db):
    row = db.conn.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()
    assert int(row["value"]) >= 14
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(intake_errors)")}
    for c in ("id", "created_at", "last_seen_at", "source_id", "tg_msg_id",
              "account_id", "stage", "error_class", "error_text", "detail",
              "occurrences", "status", "resolved_at", "resolution"):
        assert c in cols


# -- store ------------------------------------------------------------------

@pytest.fixture
def store(db):
    return IntakeErrorStore(db.conn)


def test_record_and_dedup(store):
    i1 = store.record(stage=STAGE_CAPTURE, source_id=-100, tg_msg_id=7,
                      exc=ValueError("boom"))
    i2 = store.record(stage=STAGE_CAPTURE, source_id=-100, tg_msg_id=7,
                      exc=ValueError("boom again"))
    assert i1 == i2 > 0  # same open triple -> same row, occurrences++
    rows = store.list()
    assert len(rows) == 1
    assert rows[0]["occurrences"] == 2
    assert rows[0]["error_text"] == "boom again"

    # different stage -> separate row even for the same message
    i3 = store.record(stage=STAGE_ENQUEUE, source_id=-100, tg_msg_id=7,
                      exc=RuntimeError("enqueue"))
    assert i3 != i1
    assert store.open_count() == 2


def test_dismiss_and_retried_leave_open_list(store):
    a = store.record(stage=STAGE_CAPTURE, source_id=-1, tg_msg_id=1,
                     exc=ValueError("a"))
    b = store.record(stage=STAGE_CAPTURE, source_id=-1, tg_msg_id=2,
                     exc=ValueError("b"))
    assert store.dismiss(a) is True
    assert store.dismiss(a) is False  # already resolved
    assert store.mark_retried(b) is True
    assert [r["id"] for r in store.list()] == []
    allrows = store.list(include_resolved=True)
    assert {r["status"] for r in allrows} == {"resolved", "retried"}


def test_record_never_raises_on_broken_conn(store):
    class Broken:
        def execute(self, *a, **k):
            raise Exception("db down")
        def commit(self):
            raise Exception("db down")
    broken = IntakeErrorStore(Broken())
    assert broken.record(stage=STAGE_CAPTURE, source_id=1, tg_msg_id=2,
                         exc=ValueError("x")) == -1


def test_long_error_text_truncated(store):
    i = store.record(stage=STAGE_CAPTURE, source_id=-5, tg_msg_id=9,
                     exc=ValueError("x" * 5000))
    row = store.get(i)
    assert len(row["error_text"]) == 500


# -- API --------------------------------------------------------------------

@pytest.fixture
def api(db):
    from app.api import build_app
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                max_age_seconds=3600)
    istore = IntakeErrorStore(db.conn)
    calls = []

    async def fake_readd(row):
        calls.append(row)
        if row["tg_msg_id"] == 666:
            raise RuntimeError("source message is no longer available")

    app = build_app(database=db, auth=auth, tg_client=FakeClient(),
                    events=EventLog(db.conn), intake_store=istore,
                    intake_readd=fake_readd)
    return TestClient(app), istore, calls


def test_intake_errors_require_auth(api):
    client, _, _ = api
    assert client.get("/api/intake-errors").status_code == 401


def test_intake_errors_list_dismiss_retry(api):
    client, istore, calls = api
    h = {"X-Init-Data": init_data_for()}
    ok_id = istore.record(stage=STAGE_ENQUEUE, source_id=-100, tg_msg_id=1,
                          exc=RuntimeError("enqueue failed"))
    bad_id = istore.record(stage=STAGE_CAPTURE, source_id=-100, tg_msg_id=666,
                           exc=ValueError("capture failed"))

    r = client.get("/api/intake-errors", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["open"] == 2
    assert {i["id"] for i in body["items"]} == {ok_id, bad_id}

    # retry success -> status retried, gone from the open list
    r = client.post(f"/api/intake-errors/{ok_id}/retry", headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True
    assert len(calls) == 1 and calls[0]["id"] == ok_id
    assert istore.get(ok_id)["status"] == "retried"

    # retry failure -> honest 409, row stays open with occurrences++
    r = client.post(f"/api/intake-errors/{bad_id}/retry", headers=h)
    assert r.status_code == 409
    row = istore.get(bad_id)
    assert row["status"] == "open" and row["occurrences"] == 2

    # dismiss
    r = client.post(f"/api/intake-errors/{bad_id}/dismiss", headers=h)
    assert r.status_code == 200
    assert client.get("/api/intake-errors", headers=h).json()["open"] == 0
    # dismiss again -> 404
    assert client.post(f"/api/intake-errors/{bad_id}/dismiss",
                       headers=h).status_code == 404


def test_intake_retry_missing_and_unknown(api):
    client, istore, _ = api
    h = {"X-Init-Data": init_data_for()}
    assert client.post("/api/intake-errors/9999/retry", headers=h).status_code == 404
    resolved = istore.record(stage=STAGE_CAPTURE, source_id=-1, tg_msg_id=1,
                             exc=ValueError("x"))
    istore.dismiss(resolved)
    assert client.post(f"/api/intake-errors/{resolved}/retry",
                       headers=h).status_code == 404