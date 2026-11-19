"""Tests for the event history repository."""
from __future__ import annotations

import time

from app.core.events import EventLog, Ev


def test_record_and_query(db):
    ev = EventLog(db.conn)
    eid = ev.record(Ev.VIDEO_DELIVERED, source_id=1, tg_msg_id=2, status="delivered")
    assert eid > 0
    items = ev.query(source_id=1)
    assert len(items) == 1
    assert items[0]["etype"] == Ev.VIDEO_DELIVERED
    assert items[0]["source_id"] == 1


def test_pagination_and_order(db):
    ev = EventLog(db.conn)
    for i in range(5):
        ev.record("x.type", detail=str(i))
    items = ev.query(limit=2)
    assert len(items) == 2
    # newest first
    assert int(items[0]["detail"]) == 4
    assert ev.count() == 5


def test_filter_by_type_and_status(db):
    ev = EventLog(db.conn)
    ev.record("a.one", status="ok")
    ev.record("b.two", status="error")
    assert ev.count(etype="a.one") == 1
    assert ev.count(status="error") == 1
    assert ev.distinct_types() == ["a.one", "b.two"]


def test_does_not_leak_body_text(db):
    # Only safe scalar fields; detail/error are short strings.
    ev = EventLog(db.conn)
    ev.record("system.start", detail="pid=1")
    row = db.conn.execute("SELECT * FROM events").fetchone()
    keys = set(row.keys())
    assert not ({"hash", "token", "init_data", "session"} & keys)


def test_recent_for_source(db):
    ev = EventLog(db.conn)
    ev.record("video.found", source_id=77)
    ev.record("video.found", source_id=77)
    ev.record("video.found", source_id=88)
    assert len(ev.latest_for_source(77)) == 2
