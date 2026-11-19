"""Tests for notification dedup/cooldown and system evaluate."""
from __future__ import annotations

from app.core import notify
from app.core.queue import Queue
from app.core.events import EventLog
from app.core.pause import PauseStore


class Clock:
    def __init__(self, start=1000.0):
        self.t = start
    def __call__(self):
        return self.t
    def advance(self, s):
        self.t += s


def test_first_alert_sent_immediately():
    cl = Clock()
    c = notify.AlertCenter(cooldown=1800, now_fn=cl)
    assert c.should_send("k") is True
    c.mark_sent("k")
    assert c.should_send("k") is False  # suppressed until cooldown
    cl.advance(1800)
    assert c.should_send("k") is True   # due again


def test_recovery_flow():
    cl = Clock()
    c = notify.AlertCenter(cooldown=100, now_fn=cl)
    c.mark_sent("db_down")
    assert c.recovery_due("db_down") is False  # still active
    assert c.mark_ok("db_down") is True        # was active
    assert c.recovery_due("db_down") is True
    c.record_recovered("db_down")
    assert c.recovery_due("db_down") is False


def test_evaluate_queue_stall(db):
    q = Queue(db.conn)
    q.enqueue(1001, 1)  # pending, no worker -> stall
    ev = EventLog(db.conn)
    issues = notify.evaluate(ev, q)
    assert any(i["key"] == "queue_stalled" for i in issues)


def test_evaluate_delivery_unknown(db):
    q = Queue(db.conn)
    q.enqueue(1001, 1)
    q.claim(limit=1)
    q.start_delivery(1)
    q.recover()  # -> delivery_unknown
    issues = notify.evaluate(EventLog(db.conn), q)
    assert any(i["key"] == "delivery_unknown" for i in issues)


def test_evaluate_clean(db):
    q = Queue(db.conn)
    ev = EventLog(db.conn)
    issues = notify.evaluate(ev, q)
    assert not any(i["key"] in ("queue_stalled", "delivery_unknown") for i in issues)
