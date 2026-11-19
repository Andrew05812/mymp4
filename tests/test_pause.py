"""Tests for source pause state (distinct from archiving)."""
from __future__ import annotations

import time

from app.core.pause import PauseStore


def test_pause_indefinite(db):
    ps = PauseStore(db.conn)
    ps.pause(1001)
    assert ps.is_paused(1001) is True


def test_pause_until_expires(db):
    ps = PauseStore(db.conn)
    ps.pause(1001, until=time.time() + 100)
    assert ps.is_paused(1001) is True
    ps.pause(1001, until=time.time() - 1)
    assert ps.is_paused(1001) is False


def test_unpause(db):
    ps = PauseStore(db.conn)
    ps.pause(1001)
    ps.unpause(1001)
    assert ps.is_paused(1001) is False


def test_list_and_expire(db):
    ps = PauseStore(db.conn)
    ps.pause(1001)
    ps.pause(1002, until=time.time() - 5)
    ps.pause(1003, until=time.time() + 50)
    ids = {p["source_id"] for p in ps.list_paused()}
    assert 1001 in ids and 1003 in ids and 1002 not in ids
