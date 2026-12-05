"""Tests for safe queue-task deletion (3.7.0).

Deletion is a soft-delete from the active view: the row and its history events
are preserved, list/claim/counts skip deleted rows, and risky in-flight states
(processing/sending/delivery_unknown) require an explicit force.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core.db import Database
from app.core.events import EventLog
from app.core.queue import Queue, STATUS_FAILED, STATUS_SENDING


@pytest.fixture
def q(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "q.db"))
    Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w1")
    yield queue, conn
    conn.close()


def _mk(queue, n=5):
    for i in range(n):
        queue.enqueue(1, 1000 + i, media_type="video")
    return [t["id"] for t in queue.list(limit=10)]


def test_delete_safe_state(q):
    queue, conn = q
    ids = _mk(queue)
    conn.execute("UPDATE queue SET status=? WHERE id=?", (STATUS_FAILED, ids[0]))
    conn.commit()
    r = queue.delete(ids[0])
    assert r == {"ok": True, "status": "deleted", "reason": None, "id": ids[0]}
    # hidden from active list + counts
    assert ids[0] not in [t["id"] for t in queue.list(limit=10)]
    assert queue.counts()[STATUS_FAILED] == 0


def test_delete_risky_refused_without_force(q):
    queue, conn = q
    ids = _mk(queue)
    queue.start_delivery(ids[0])  # -> sending
    r = queue.delete(ids[0])
    assert r["ok"] is False and r["status"] == "refused"
    assert "sending" in r["reason"]
    # still present
    assert ids[0] in [t["id"] for t in queue.list(limit=10)]


def test_delete_risky_with_force(q):
    queue, conn = q
    ids = _mk(queue)
    queue.start_delivery(ids[0])  # -> sending
    r = queue.delete(ids[0], force=True)
    assert r["ok"] is True and r["status"] == "deleted"
    assert ids[0] not in [t["id"] for t in queue.list(limit=10)]


def test_deleted_not_claimed(q):
    queue, conn = q
    ids = _mk(queue)
    queue.delete(ids[0])  # safe (pending)
    claimed = queue.claim("w1", limit=10)
    assert ids[0] not in [t["id"] for t in claimed]


def test_history_preserved_on_delete(q):
    queue, conn = q
    ids = _mk(queue)
    conn.execute("UPDATE queue SET status=? WHERE id=?", (STATUS_FAILED, ids[0]))
    conn.commit()
    queue.delete(ids[0])
    n = conn.execute(
        "SELECT COUNT(*) FROM events WHERE etype='queue.deleted'").fetchone()[0]
    assert n == 1
    # the underlying row still exists (soft), just marked deleted
    row = conn.execute("SELECT deleted_at FROM queue WHERE id=?", (ids[0],)).fetchone()
    assert row is not None and row[0] is not None


def test_double_delete_idempotent(q):
    queue, conn = q
    ids = _mk(queue)
    queue.delete(ids[0])
    r = queue.delete(ids[0])
    assert r["status"] == "already_gone" and r["ok"] is True


def test_delete_many(q):
    queue, conn = q
    ids = _mk(queue, 3)
    for i in ids:
        conn.execute("UPDATE queue SET status=? WHERE id=?", (STATUS_FAILED, i))
    conn.commit()
    results = queue.delete_many(ids)
    assert all(r["status"] == "deleted" for r in results)
    assert queue.counts()[STATUS_FAILED] == 0
