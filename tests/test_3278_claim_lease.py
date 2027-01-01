"""3.27.8 — claim() reclaims EXPIRED leases (a worker that died without a
restart must not strand its tasks in `processing` forever; recover() only
ran at startup). Semantics mirror recover(): processing → pending (safe to
redo); sending → delivery_unknown (a send may have reached Telegram)."""
from __future__ import annotations

import time

from app.core.queue import (
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_SENDING,
    STATUS_UNKNOWN,
    Queue,
)


def _conn(tmp_path):
    import sqlite3
    conn = sqlite3.connect(str(tmp_path / "q.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    from app.core import db as dbmod
    dbmod.Database(conn)  # constructor runs migrations
    return conn


def _q(conn, now=1000.0, **kw):
    kw.setdefault("lease_seconds", 300)
    return Queue(conn, now_fn=lambda: now, worker_id="w", **kw)


def test_claim_reclaims_expired_processing_lease(tmp_path):
    conn = _conn(tmp_path)
    q = _q(conn, now=1000.0)
    tid, _ = q.enqueue(1001, 7, source_title="T")
    # a dead worker left this task mid-flight, lease long expired
    conn.execute(
        "UPDATE queue SET status=?, lease_until=?, lease_owner=? WHERE id=?",
        (STATUS_PROCESSING, 500.0, "dead-worker", tid))
    conn.commit()
    got = q.claim()
    assert [t["id"] for t in got] == [tid]
    row = q.get(tid)
    assert row["status"] == STATUS_PROCESSING
    assert row["lease_owner"] == "w"


def test_claim_sends_expired_sending_to_unknown(tmp_path):
    conn = _conn(tmp_path)
    q = _q(conn, now=1000.0)
    tid, _ = q.enqueue(1002, 7, source_title="T")
    conn.execute(
        "UPDATE queue SET status=?, lease_until=?, lease_owner=? WHERE id=?",
        (STATUS_SENDING, 500.0, "dead-worker", tid))
    conn.commit()
    got = q.claim()  # must NOT blindly re-send a possible delivery
    assert got == []
    assert q.get(tid)["status"] == STATUS_UNKNOWN


def test_claim_leaves_live_leases_alone(tmp_path):
    conn = _conn(tmp_path)
    q = _q(conn, now=1000.0)
    a, _ = q.enqueue(1003, 7, source_title="A")
    b, _ = q.enqueue(1004, 7, source_title="B")
    conn.execute(
        "UPDATE queue SET status=?, lease_until=?, lease_owner=? WHERE id=?",
        (STATUS_PROCESSING, 5000.0, "live-worker", a))  # lease still valid
    conn.commit()
    got = q.claim(limit=2)
    assert [t["id"] for t in got] == [b]
    assert q.get(a)["status"] == STATUS_PROCESSING  # untouched
    assert q.get(a)["lease_owner"] == "live-worker"