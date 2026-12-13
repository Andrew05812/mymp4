"""3.13.0 T5 (FR-11): multi-account completeness.

* T5.1 — per-account source import (unified catalog, dedup by channel_id,
  source_accounts pairs for the media resolver's candidate order).
* T5.2 — account-aware media resolution (candidate order, per-account
  session resolution, honest 502 with per-account reasons, the primary-only
  path unchanged).
* T5.3 — removing an account reassigns its queue tasks (no fan-orphans).
* T5.4 — session_path never leaves the API (explicit column lists).
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core.accounts import AccountStore, DEFAULT_ACCOUNT_ID
from app.core.db import Database


@pytest.fixture
def store(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "ac.db"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    conn.execute("INSERT INTO categories(name, topic_id, min_seconds) VALUES ('C', 1, 0)")
    conn.commit()
    s = AccountStore(conn)
    yield s, db, conn
    conn.close()


def test_session_path_never_in_public_rows(store):
    """T5.4: the API surface must not leak internal session file paths."""
    s, db, conn = store
    aid = s.add(username="u2", user_id=11,
                session_path="/home/adelf/projects/tg-video/data/secret2.session")
    pub = s.get(aid)
    assert pub is not None and "session_path" not in pub
    for row in s.list():
        assert "session_path" not in row
    # the internal accessor still has it (account_manager needs it)
    full = s.get_full(aid)
    assert full["session_path"].endswith("secret2.session")


def test_import_sources_new_owned_and_deduped(store):
    """T5.1: new channels are created owned by the importing account; known
    channels keep their row (first importer wins) but the (channel, account)
    pair is recorded for the media resolver."""
    s, db, conn = store
    a2 = s.add(username="u2", user_id=11)
    res = db.import_sources([101, 102], account_id=a2)
    assert res == {"added": 2, "existing": 0}
    srcs = db.all_sources()
    assert srcs[101]["account_id"] == a2
    assert srcs[102]["account_id"] == a2
    # (channel, account) pairs
    n = conn.execute(
        "SELECT COUNT(*) FROM source_accounts WHERE account_id=? AND channel_id IN (101,102)",
        (a2,)).fetchone()[0]
    assert n == 2

    # a channel the primary already configured: the row is NOT stolen...
    db.set_assignment(201, 1)
    res2 = db.import_sources([101, 201], account_id=a2)
    assert res2 == {"added": 0, "existing": 2}
    assert db.all_sources()[201]["account_id"] is None  # legacy primary row
    # ...but account 2 is now a known viewer of 201 (media fallback):
    n2 = conn.execute(
        "SELECT COUNT(*) FROM source_accounts WHERE channel_id=201 AND account_id=?",
        (a2,)).fetchone()[0]
    assert n2 == 1
    # idempotent: importing twice does not duplicate anything
    res3 = db.import_sources([201], account_id=a2)
    assert res3 == {"added": 0, "existing": 1}
    n3 = conn.execute(
        "SELECT COUNT(*) FROM source_accounts WHERE channel_id=201 AND account_id=?",
        (a2,)).fetchone()[0]
    assert n3 == 1


def test_remove_reassigns_queue_tasks(store):
    """T5.3: a removed account's queue tasks move to the receiving account —
    left detached they would fail with 'account N is not connected'."""
    from app.core.events import EventLog
    from app.core.queue import Queue
    s, db, conn = store
    a2 = s.add(username="u2", user_id=11)
    conn.execute("INSERT INTO sources(channel_id, category_id) VALUES (301, 1)")
    conn.execute("UPDATE sources SET account_id=? WHERE channel_id=301", (a2,))
    conn.commit()
    q = Queue(conn, eventlog=EventLog(conn))
    q.enqueue(301, 55, account_id=a2)
    res = s.remove(a2)
    assert res["ok"] is True
    assert res["reassigned_tasks"] == 1
    assert res["reassigned_to"] == DEFAULT_ACCOUNT_ID
    row = conn.execute(
        "SELECT account_id FROM queue WHERE source_id=301 AND tg_msg_id=55").fetchone()
    assert row["account_id"] == DEFAULT_ACCOUNT_ID
    # the source row was reassigned too (existing behaviour)
    assert conn.execute(
        "SELECT account_id FROM sources WHERE channel_id=301").fetchone()[0] == DEFAULT_ACCOUNT_ID
