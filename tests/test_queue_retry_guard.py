"""3.13.0 T2.2: manual retry must not touch tasks that are mid-flight or whose
delivery is unconfirmed.

retry / retry_many only accept RETRY_SAFE statuses (pending, retry_wait,
failed, dead_letter, cancelled). processing / sending / delivery_unknown /
succeeded are refused with an actionable reason; the API answers 409 for
risky/unknown/succeeded. delivery_unknown is resolved ONLY via the explicit
operator-confirmed verify-retry (the UI already hides "Повторить" for those).
"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core.db import Database
from app.core.events import EventLog
from app.core.posts import PostStore
from app.core.queue import (Queue, STATUS_FAILED, STATUS_PENDING,
                            STATUS_PROCESSING, STATUS_SENDING, STATUS_SUCCEEDED,
                            STATUS_UNKNOWN)

BOT = "TEST:BOT"
OWNER = 123


def _init_data() -> str:
    data = {"user": f'{{"id":{OWNER}}}', "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H():
    return {"X-Init-Data": _init_data()}


class FakeClient:
    def is_connected(self):
        return True


@pytest.fixture
def q(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "q.db"))
    Database(conn)
    queue = Queue(conn, eventlog=EventLog(conn), worker_id="w1")
    yield queue, conn
    conn.close()


def _mk(queue, n=5):
    for i in range(n):
        queue.enqueue(1, 1000 + i, media_type="video")
    return [t["id"] for t in queue.list(limit=10)]


def _set_status(conn, tid, status):
    conn.execute("UPDATE queue SET status=? WHERE id=?", (status, tid))
    conn.commit()


# -- queue-level guard --------------------------------------------------------

def test_retry_allows_safe_statuses(q):
    queue, conn = q
    ids = _mk(queue)
    assert queue.retry_refusal(ids[0]) is None          # pending
    assert queue.retry(ids[0]) is True
    for st in (STATUS_FAILED,):
        _set_status(conn, ids[1], st)
        assert queue.retry(ids[1]) is True
        assert queue.get(ids[1])["status"] == STATUS_PENDING


def test_retry_refuses_active_unknown_succeeded(q):
    queue, conn = q
    ids = _mk(queue)

    # sending -> refused, state untouched
    queue.start_delivery(ids[0])
    assert queue.get(ids[0])["status"] == STATUS_SENDING
    reason = queue.retry_refusal(ids[0])
    assert reason and "sending" in reason
    assert queue.retry(ids[0]) is False
    assert queue.get(ids[0])["status"] == STATUS_SENDING

    # processing -> refused
    _set_status(conn, ids[1], STATUS_PROCESSING)
    reason = queue.retry_refusal(ids[1])
    assert reason and "processing" in reason
    assert queue.retry(ids[1]) is False

    # delivery_unknown -> refused, but verify-retry is the right way
    queue.mark_unknown(ids[2], reason="unconfirmed")
    reason = queue.retry_refusal(ids[2])
    assert reason and "unconfirmed" in reason
    assert queue.retry(ids[2]) is False
    assert queue.get(ids[2])["status"] == STATUS_UNKNOWN
    assert queue.verify_and_retry(ids[2]) is True
    assert queue.get(ids[2])["status"] == STATUS_PENDING

    # succeeded -> refused (re-running a delivered task = duplicate request)
    queue.complete(ids[3])
    reason = queue.retry_refusal(ids[3])
    assert reason and "succeeded" in reason
    assert queue.retry(ids[3]) is False


def test_verify_and_retry_guard_rejects_non_unknown_states(q):
    """P1 product-completion: verify_and_retry ONLY resets delivery_unknown.

    Before the guard the bare UPDATE reset ANY state to pending — a stray
    call on a succeeded/sending task would re-send a delivered video."""
    queue, conn = q
    ids = _mk(queue)

    # sending task: refused, state untouched
    queue.start_delivery(ids[0])
    assert queue.verify_and_retry(ids[0]) is False
    assert queue.get(ids[0])["status"] == STATUS_SENDING

    # succeeded task: refused — this is the duplicate-send guard
    queue.complete(ids[1])
    assert queue.verify_and_retry(ids[1]) is False
    assert queue.get(ids[1])["status"] == STATUS_SUCCEEDED

    # pending task: refused (normal retry path owns those)
    assert queue.verify_and_retry(ids[2]) is False
    assert queue.get(ids[2])["status"] == STATUS_PENDING

    # delivery_unknown: allowed (the operator's confirmed retry)
    queue.mark_unknown(ids[3], reason="unconfirmed")
    assert queue.verify_and_retry(ids[3]) is True
    assert queue.get(ids[3])["status"] == STATUS_PENDING

    # missing task: False, no crash
    assert queue.verify_and_retry(99999) is False


def test_retry_unknown_task_id(q):
    queue, conn = q
    assert queue.retry_refusal(99999) is not None
    assert queue.retry(99999) is False


def test_retry_many_splits_applied_and_rejected(q):
    queue, conn = q
    ids = _mk(queue)
    _set_status(conn, ids[0], STATUS_FAILED)
    queue.mark_unknown(ids[1], reason="unconfirmed")
    res = queue.retry_many([ids[0], ids[1], ids[2], 99999])
    assert res["applied"] == [ids[0], ids[2]]     # failed + pending
    rej = {r["id"]: r["reason"] for r in res["rejected"]}
    assert set(rej) == {ids[1], 99999}
    assert "unconfirmed" in rej[ids[1]]
    assert queue.get(ids[0])["status"] == STATUS_PENDING
    assert queue.get(ids[1])["status"] == STATUS_UNKNOWN


def test_retry_all_unchanged_scope(q):
    """retry_all keeps its scope (failed + dead_letter) — no regression."""
    queue, conn = q
    ids = _mk(queue)
    _set_status(conn, ids[0], STATUS_FAILED)
    queue.mark_unknown(ids[1], reason="unconfirmed")
    n = queue.retry_all()
    assert n == 1
    assert queue.get(ids[0])["status"] == STATUS_PENDING
    assert queue.get(ids[1])["status"] == STATUS_UNKNOWN


# -- HTTP API ------------------------------------------------------------------

@pytest.fixture
def api(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    posts = PostStore(conn)
    import app.core.auth as authmod
    from app.core.accounts import AccountStore
    from app.core.password_auth import Access
    from app.api import build_app
    auth = authmod.TelegramAuth(bot_tokens=[BOT], owner_id=OWNER,
                                max_age_seconds=3600)
    app = build_app(database=db, auth=auth, tg_client=FakeClient(), events=el,
                    queue=queue, pause_store=None, rule_resolver=None,
                    source_cache=None, refresher=None, post_store=posts,
                    access=Access(conn), account_store=AccountStore(conn),
                    frame_dir=tmp_path / "frames", auth_required=False)
    yield TestClient(app), queue, posts
    conn.close()


def test_api_retry_409_for_unconfirmed(api):
    client, queue, _ = api
    tid, _ = queue.enqueue(1, 5000)
    queue.mark_unknown(tid, reason="unconfirmed")
    r = client.post(f"/api/queue/{tid}/retry", headers=H())
    assert r.status_code == 409
    assert "unconfirmed" in r.json()["detail"]
    # the correct path still works
    r2 = client.post(f"/api/queue/{tid}/verify-retry", headers=H())
    assert r2.status_code == 200
    assert queue.get(tid)["status"] == STATUS_PENDING


def test_api_retry_409_for_succeeded_and_sending(api):
    client, queue, _ = api
    t1, _ = queue.enqueue(1, 5001)
    queue.complete(t1)
    assert client.post(f"/api/queue/{t1}/retry", headers=H()).status_code == 409

    t2, _ = queue.enqueue(1, 5002)
    queue.start_delivery(t2)
    assert client.post(f"/api/queue/{t2}/retry", headers=H()).status_code == 409


def test_api_retry_200_for_failed(api):
    client, queue, _ = api
    tid, _ = queue.enqueue(1, 5003)
    queue.fail(tid, error="boom")
    r = client.post(f"/api/queue/{tid}/retry", headers=H())
    assert r.status_code == 200
    assert queue.get(tid)["status"] == STATUS_PENDING


def test_api_retry_bulk_reports_rejected(api):
    client, queue, _ = api
    a, _ = queue.enqueue(1, 5010)
    b, _ = queue.enqueue(1, 5011)
    c, _ = queue.enqueue(1, 5012)
    queue.fail(a, error="boom")
    queue.mark_unknown(b, reason="unconfirmed")
    r = client.post("/api/queue/retry", headers=H(), json={"task_ids": [a, b, c]})
    assert r.status_code == 200
    body = r.json()
    assert body["retried"] == 2
    assert [x["id"] for x in body["rejected"]] == [b]


# -- T2.3: queue/history navigation resolves post_id ---------------------------

def test_api_queue_rows_carry_resolved_post_id(api):
    client, queue, posts = api
    class M:
        def __init__(s):
            s.video = 1
            s.photo = None
            s.gif = False
            s.video_note = None
            s.document = None
            s.animation = None
            s.text = "x"

    p = posts.capture_single(source_id=77, origin_chat=-1000,
                             origin_msg_id=8888, message=M())
    tid, _ = queue.enqueue(77, 8888, media_type="video")
    r = client.get("/api/queue", headers=H())
    assert r.status_code == 200
    item = [it for it in r.json()["items"] if it["id"] == tid][0]
    assert item["post_id"] == p.id
