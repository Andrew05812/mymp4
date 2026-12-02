"""Tests for the persistent processing queue (no real Telegram)."""
from __future__ import annotations

from app.core.queue import (
    STATUS_DEAD_LETTER,
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_RETRY,
    STATUS_SUCCEEDED,
    Queue,
)


class Clock:
    """Controllable clock to simulate retry backoff without sleeping."""
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def make_queue(db, **kw):
    kw.setdefault("max_attempts", 3)
    kw.setdefault("base_backoff", 120)
    kw.setdefault("lease_seconds", 300)
    return Queue(db.conn, now_fn=Clock(), **kw)


def test_enqueue_and_dedupe(db):
    q = make_queue(db)
    tid, created = q.enqueue(1001, 1, destination=5)
    assert created is True
    tid2, created2 = q.enqueue(1001, 1, destination=5)
    assert tid2 == tid and created2 is False


def test_claim_and_complete(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    claimed = q.claim("w1", limit=1)
    assert len(claimed) == 1
    assert claimed[0]["status"] == STATUS_PROCESSING
    assert claimed[0]["attempts"] == 1
    assert q.complete(tid, destination=7)
    assert q.counts()[STATUS_SUCCEEDED] == 1


def test_claim_empty_when_none_pending(db):
    q = make_queue(db)
    assert q.claim("w1", limit=1) == []


def test_recover_reclaims_stuck_processing(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    assert q.counts()[STATUS_PROCESSING] == 1
    rec = q.recover()
    assert rec["processing"] == 1
    assert q.counts()[STATUS_PENDING] == 1


def test_fail_to_retry_then_dead_letter(db):
    clock = Clock()
    q = Queue(db.conn, max_attempts=2, base_backoff=60, lease_seconds=300,
              now_fn=clock)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    st = q.fail(tid, error="boom")
    assert st == STATUS_RETRY
    assert q.counts()[STATUS_RETRY] == 1
    # retry not due yet
    assert q.claim("w1", limit=1) == []
    clock.advance(61)          # backoff elapsed
    assert q.recover()["retry_wait"] == 1
    q.claim("w1", limit=1)     # attempts -> 2 >= max_attempts
    st = q.fail(tid, error="boom again")
    assert st == STATUS_DEAD_LETTER
    assert q.counts()[STATUS_DEAD_LETTER] == 1


def test_cancel_then_retry(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    assert q.cancel(tid) is True
    assert q.counts()["cancelled"] == 1
    assert q.retry(tid) is True
    assert q.counts()[STATUS_PENDING] == 1


def test_pause_flag(db):
    q = make_queue(db)
    assert q.is_paused() is False
    q.set_paused(True)
    assert q.is_paused() is True
    q.set_paused(False)
    assert q.is_paused() is False


def test_retry_all(db):
    clock = Clock()
    q = Queue(db.conn, max_attempts=2, base_backoff=60, lease_seconds=300,
              now_fn=clock)
    for i in range(3):
        tid, _ = q.enqueue(2000 + i, i)
        q.claim("w1", limit=1)
        q.fail(tid, error="x")
    assert q.counts()[STATUS_RETRY] == 3
    clock.advance(61)
    q.recover()
    q.claim("w1", limit=3)
    for t in q.list(status=STATUS_PROCESSING):
        q.fail(t["id"], error="y")
    assert q.counts()[STATUS_DEAD_LETTER] == 3
    assert q.retry_all() == 3
    assert q.counts()[STATUS_PENDING] == 3


def test_list_pagination(db):
    q = make_queue(db)
    for i in range(5):
        q.enqueue(3000 + i, i)
    items = q.list(limit=2)
    assert len(items) == 2
    assert q.counts()[STATUS_PENDING] == 5


def test_start_delivery_sets_sending(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)
    assert q.get(tid)["status"] == "sending"
    assert q.get(tid)["operation_id"]


def test_recover_sending_to_delivery_unknown(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)  # simulate crash mid-send
    assert q.counts()["sending"] == 1
    rec = q.recover()
    assert rec["sending"] == 1
    assert q.get(tid)["status"] == "delivery_unknown"
    # delivery_unknown is never auto-claimed/resumed
    assert q.claim("w1", limit=1) == []
    assert q.counts()["delivery_unknown"] == 1


def test_complete_stores_delivered_msg_id(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)
    assert q.complete(tid, destination=5, delivered_msg_id=777)
    row = q.get(tid)
    assert row["status"] == "succeeded"
    assert row["delivered_msg_id"] == 777


def test_verify_and_retry_delivery_unknown(db):
    q = make_queue(db)
    tid, _ = q.enqueue(1001, 1)
    q.claim("w1", limit=1)
    q.start_delivery(tid)
    q.recover()
    assert q.get(tid)["status"] == "delivery_unknown"
    assert q.verify_and_retry(tid) is True
    assert q.get(tid)["status"] == "pending"
