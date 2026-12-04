"""Tests for the VideoProcessor pipeline (no real Telegram)."""
from __future__ import annotations

import asyncio
from datetime import datetime

from app.core.events import EventLog
from app.core.processor import VideoProcessor
from app.core.queue import Queue
from app.core.rules import RuleResolver


class _A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeClient:
    def __init__(self, msg):
        self.msg = msg

    async def get_messages(self, peer, ids):
        return self.msg


class FakeSink:
    def __init__(self):
        self.sent = []

    async def send_file(self, chat, media, *, caption, reply_to):
        self.sent.append((chat, caption, reply_to))
        return True

    async def send_album(self, chat, media, *, caption, reply_to):
        self.sent.append((chat, caption, reply_to))
        return True


def make_processor(db, sink):
    ev = EventLog(db.conn)
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1",
        source_info=lambda sid: ("Chan", "ch"), sink=sink)


def _msg(duration=60, text="hello"):
    return _A(id=5, chat_id=1001,
              date=datetime(2026, 5, 12, 10, 30), text=text,
              media="media", grouped_id=None,
              video=_A(duration=duration, size=1000, w=1920, h=1080))


def _run(proc, client, q):
    async def run():
        t = q.claim(limit=1)[0]
        return await proc.process(client, q, t)
    return asyncio.run(run())


def test_single_video_delivered(db):
    db.create_category("C1", topic_id=7, min_seconds=0)
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_processor(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert len(sink.sent) == 1
    assert db.is_sent(1001, 5) is True


def test_filtered_by_duration(db):
    db.create_category("C1", topic_id=7, min_seconds=120)
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_processor(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "filtered"
    assert len(sink.sent) == 0


def test_duplicate_not_resent(db):
    db.create_category("C1", topic_id=7, min_seconds=0)
    db.mark_sent(1001, 5)
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_processor(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "duplicate"
    assert len(sink.sent) == 0


def test_message_not_found_dead_letter(db):
    db.create_category("C1", topic_id=7, min_seconds=0)
    q = Queue(db.conn)
    q.enqueue(1001, 999)
    sink = FakeSink()
    st = _run(make_processor(db, sink), FakeClient(None), q)
    assert st == "dead_letter"
    assert q.counts()["dead_letter"] == 1


def test_message_not_found_emits_single_dead_letter_event(db):
    """P4 3.5.6: one lost video must show ONCE in History (video.dead_letter),
    not as a redundant second video.delivery_failed."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev)
    q.enqueue(1001, 999)
    proc = VideoProcessor(resolver=RuleResolver(db.conn), is_sent=db.is_sent,
                          mark_sent=db.mark_sent, events=ev, target_chat=-100,
                          category_of=lambda sid: 1, category_topic=lambda cid: 7,
                          category_name=lambda cid: "C1",
                          source_info=lambda sid: ("Chan", "ch"), sink=FakeSink())
    _run(proc, FakeClient(None), q)
    dead = ev.query(etype="video.dead_letter", source_id=1001)
    failed = ev.query(etype="video.delivery_failed", source_id=1001)
    assert len(dead) == 1, dead
    assert len(failed) == 0, failed


class _RaisingSink:
    """A sink whose send_file raises, to drive the retry/fail paths."""
    def __init__(self, exc):
        self.exc = exc; self.sent = []
    async def send_file(self, chat, media, *, caption, reply_to):
        raise self.exc
    async def send_album(self, chat, media, *, caption, reply_to):
        raise self.exc


def test_floodwait_emits_single_retry_event(db):
    """P4 3.5.6: a FloodWait (transient) emits exactly ONE video.retry — not a
    doubled retry, and not a contradictory video.delivery_failed."""
    from telethon.errors import FloodWaitError
    db.create_category("C1", topic_id=7, min_seconds=0)
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev)
    q.enqueue(1001, 5)
    proc = VideoProcessor(resolver=RuleResolver(db.conn), is_sent=db.is_sent,
                          mark_sent=db.mark_sent, events=ev, target_chat=-100,
                          category_of=lambda sid: 1, category_topic=lambda cid: 7,
                          category_name=lambda cid: "C1",
                          source_info=lambda sid: ("Chan", "ch"),
                          sink=_RaisingSink(FloodWaitError(None, 30)))
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "retry_wait"
    assert len(ev.query(etype="video.retry", source_id=1001)) == 1
    assert len(ev.query(etype="video.delivery_failed", source_id=1001)) == 0


def test_transient_error_emits_single_retry_not_failed(db):
    """P4 3.5.6: a transient send error is a RETRY, not a delivery failure —
    exactly one video.retry, zero video.delivery_failed, so History does not
    make a retrying video look permanently failed."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev)
    q.enqueue(1001, 5)
    proc = VideoProcessor(resolver=RuleResolver(db.conn), is_sent=db.is_sent,
                          mark_sent=db.mark_sent, events=ev, target_chat=-100,
                          category_of=lambda sid: 1, category_topic=lambda cid: 7,
                          category_name=lambda cid: "C1",
                          source_info=lambda sid: ("Chan", "ch"),
                          sink=_RaisingSink(RuntimeError("boom")))
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "retry_wait"
    assert len(ev.query(etype="video.retry", source_id=1001)) == 1
    assert len(ev.query(etype="video.delivery_failed", source_id=1001)) == 0


class _SentMsg:
    def __init__(self, id):
        self.id = id


def test_delivered_msg_id_captured(db):
    db.create_category("C1", topic_id=7, min_seconds=0)
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    sink.send_file = _async_send_returns_id
    st = _run(make_processor(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    row = q.get(1)
    assert row["delivered_msg_id"] == 9001


async def _async_send_returns_id(chat, media, *, caption, reply_to):
    return _SentMsg(9001)
