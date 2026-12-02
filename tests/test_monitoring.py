"""Tests for source health monitoring statuses."""
from __future__ import annotations

import time

from app.core import monitoring as mon
from app.core.events import Ev, EventLog
from app.core.pause import PauseStore
from app.core.sources import Source, SourceKind


def _src(sid, title="Chan"):
    return Source(sid, title, SourceKind.CHANNEL, username="ch")


def _inject(conn, sid, etype, ts):
    conn.execute(
        "INSERT INTO events(ts, etype, source_id) VALUES(?,?,?)",
        (ts, etype, sid))
    conn.commit()


def test_unknown_when_no_events(db):
    health = mon.source_health(db, EventLog(db.conn), PauseStore(db.conn), [_src(-100)])
    assert health[0]["status"] == mon.ST_UNKNOWN


def test_active_with_recent_event(db):
    _inject(db.conn, -100, Ev.VIDEO_DELIVERED, time.time())
    health = mon.source_health(db, EventLog(db.conn), PauseStore(db.conn), [_src(-100)])
    assert health[0]["status"] == mon.ST_ACTIVE
    assert health[0]["delivered_24h"] >= 1


def test_archived_takes_priority(db):
    db.archive(-100)
    health = mon.source_health(db, EventLog(db.conn), PauseStore(db.conn), [_src(-100)])
    assert health[0]["status"] == mon.ST_ARCHIVED


def test_paused_takes_priority(db):
    ps = PauseStore(db.conn)
    ps.pause(-100)
    health = mon.source_health(db, EventLog(db.conn), ps, [_src(-100)])
    assert health[0]["status"] == mon.ST_PAUSED


def test_quiet_when_old_activity_only(db):
    _inject(db.conn, -100, Ev.VIDEO_DELIVERED, time.time() - 400000)
    health = mon.source_health(db, EventLog(db.conn), PauseStore(db.conn), [_src(-100)])
    assert health[0]["status"] == mon.ST_QUIET


def test_access_lost_status(db):
    _inject(db.conn, -100, "source.access_lost", time.time())
    health = mon.source_health(db, EventLog(db.conn), PauseStore(db.conn), [_src(-100)])
    assert health[0]["status"] == mon.ST_ACCESS_LOST


def test_summarize_counts(db):
    _inject(db.conn, -100, Ev.VIDEO_DELIVERED, time.time())
    db.archive(-200)
    health = mon.source_health(db, EventLog(db.conn), PauseStore(db.conn),
                               [_src(-100), _src(-200)])
    s = mon.summarize(health)
    assert s.get(mon.ST_ACTIVE) == 1
    assert s.get(mon.ST_ARCHIVED) == 1
