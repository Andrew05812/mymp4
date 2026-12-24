"""3.15.6: a rules-filtered task is NOT a delivery.

Owner defect: «под фильтр только опубликованные попадают те, которые не
прошли фильтрацию» (post 14995). Root cause: the filtered path closed the
queue row via queue.complete() => status 'succeeded', so publication_for()
(and the «только опубликованные» catalog filter, and the «Опубликовано»
badge) claimed a delivery that never happened.

Now the terminal state is `filtered`: honest in every verdict.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
os.environ.setdefault("BOT_TOKEN", "TEST:BOT")
os.environ.setdefault("OWNER_ID", "1")
os.environ.setdefault("TARGET_CHAT", "-1000000000001")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from app.core.queue import (Queue, STATUS_FILTERED, STATUS_PENDING,
                            STATUS_PROCESSING)


# ----------------------------------------------------- queue.filtered()
def test_filtered_status_roundtrip(db):
    q = Queue(db.conn)
    q.enqueue(-1001234567890, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    assert task["status"] in (STATUS_PROCESSING, STATUS_PENDING)
    assert q.filtered(task["id"], reason="длительность 31с меньше минимума 60с")
    row = db.conn.execute(
        "SELECT status, last_error, completed_at FROM queue WHERE id=?",
        (task["id"],)).fetchone()
    assert row["status"] == STATUS_FILTERED
    assert "длительность" in (row["last_error"] or "")
    assert row["completed_at"] is not None


def test_filtered_task_is_not_a_publication(db):
    """The exact owner complaint: a filtered post must NOT appear under
    «только опубликованные» / «Опубликовано»."""
    q = Queue(db.conn)
    q.enqueue(-1001234567890, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    q.filtered(task["id"], reason="min duration")
    assert q.publication_for(-1001234567890, 14995) is None
    # a REAL delivery next to it still counts
    q.enqueue(-1001234567890, 14996, media_type="video")
    t2 = q.claim(limit=1)[0]
    q.complete(t2["id"], destination=-1004202424528, delivered_msg_id=77)
    assert q.publication_for(-1001234567890, 14996)["delivered_msg_id"] == 77


def test_filtered_reason_is_clamped(db):
    q = Queue(db.conn)
    q.enqueue(-1001234567890, 1, media_type="video")
    task = q.claim(limit=1)[0]
    q.filtered(task["id"], reason="x" * 1000)
    row = db.conn.execute(
        "SELECT last_error FROM queue WHERE id=?", (task["id"],)).fetchone()
    assert len(row["last_error"]) <= 300


def test_filtered_stats_prune_and_delete_safe(db):
    q = Queue(db.conn)
    q.enqueue(-1001234567890, 2, media_type="video")
    task = q.claim(limit=1)[0]
    q.filtered(task["id"])
    counts = q.counts()
    assert counts.get(STATUS_FILTERED) == 1
    assert STATUS_FILTERED in Queue.DELETE_SAFE
    # prune keeps the terminal chain honest
    assert q.prune(keep=5000) == 0


def test_filtered_only_from_active_states(db):
    q = Queue(db.conn)
    q.enqueue(-1001234567890, 3, media_type="video")
    task = q.claim(limit=1)[0]
    q.complete(task["id"], destination=-1004202424528, delivered_msg_id=5)
    # a delivered task must NEVER be rewritten to filtered
    assert not q.filtered(task["id"], reason="late race")
    row = db.conn.execute(
        "SELECT status FROM queue WHERE id=?", (task["id"],)).fetchone()
    assert row["status"] == "succeeded"


# ------------------------------------------------- processor: filter path
def test_processor_filter_closes_row_as_filtered(db):
    from app.core.processor import VideoProcessor

    class Resolver:
        def evaluate_message(self, msg, *, source_id, category_id):
            return False, "длительность 31с меньше минимума 60с"

    class Sink:
        def __init__(self):
            self.sent = []

        async def send_file(self, *a, **k):
            self.sent.append(a)

        async def send_album(self, *a, **k):
            self.sent.append(a)

    import asyncio
    q = Queue(db.conn)
    q.enqueue(-1002123508241, 14995, media_type="video")
    task = q.claim(limit=1)[0]

    class Msg:
        id = 14995
        text = ""
        media = object()
        video = None
        photo = None
        date = None
        file = None

    class FakeClient:
        def __init__(self, msg):
            self._msg = msg

        async def get_messages(self, peer, ids):
            return [self._msg]

        async def is_connected(self):
            return True

    p = VideoProcessor(
        resolver=Resolver(), is_sent=lambda *a, **k: False,
        mark_sent=lambda *a, **k: None, events=None,
        target_chat=-1004202424528, category_of=lambda s: None,
        category_topic=lambda c: None, category_name=lambda c: "",
        source_info=lambda s: ("Щавель", None), sink=Sink(), post_store=None,
        frame_dir=None)
    out = asyncio.run(p.process(FakeClient(Msg()), q, task))
    assert out == "filtered"
    row = db.conn.execute(
        "SELECT status, last_error FROM queue WHERE id=?",
        (task["id"],)).fetchone()
    assert row["status"] == STATUS_FILTERED
    assert "длительность" in (row["last_error"] or "")
    assert q.publication_for(-1002123508241, 14995) is None