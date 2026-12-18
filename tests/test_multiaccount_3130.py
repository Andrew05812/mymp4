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


def test_album_over_cap_is_honest_not_silent(tmp_path):
    """T3.2: the 10-item cap (a Telegram SERVER-SIDE limit) must never drop a
    tail item silently — a warning is logged and exactly the first 10 are
    kept, so the catalog and the delivery stay consistent."""
    import asyncio
    import logging

    from app.core.capture import MAX_ALBUM_ITEMS, PostCapture
    from app.core.db import Database
    from app.core.posts import PostStore

    conn = sqlite3.connect(str(tmp_path / "c.db"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    Database(conn)
    store = PostStore(conn)

    class M:
        def __init__(s, mid, grouped):
            s.id = mid
            s.chat_id = -2000
            s.grouped_id = grouped
            s.photo = 1
            s.video = None
            s.gif = False
            s.video_note = None
            s.document = None
            s.animation = None
            s.text = ""

    cap = PostCapture(store, album_timeout=0)
    msgs = [M(100 + i, 77) for i in range(MAX_ALBUM_ITEMS + 2)]
    records = []

    class _H(logging.Handler):
        def emit(s, rec):
            records.append(rec.getMessage())

    logger = logging.getLogger("app.core.capture")
    logger.setLevel(logging.DEBUG)
    h = _H()
    logger.addHandler(h)
    try:
        async def run():
            for m in msgs:
                await cap.on_message(m, source_id=10, account_id=None)
        asyncio.run(run())
    finally:
        logger.removeHandler(h)
    # the (impossible) over-cap case was logged, not swallowed
    assert any("10-item" in r for r in records), records
    # 3.15.0 FR-03 (no-loss contract): the catalog keeps EVERY item in order —
    # an over-cap group is never silently truncated; the anomaly is surfaced
    # via the log (and the intake journal when a store is wired).
    posts = store.list_posts(source_id=10)
    assert len(posts) == 1
    assert len(posts[0].items) == MAX_ALBUM_ITEMS + 2
    assert [it["origin_msg_id"] for it in posts[0].items][:3] == [100, 101, 102]
