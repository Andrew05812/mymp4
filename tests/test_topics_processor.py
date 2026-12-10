"""3.10.0 FR-08: drive the processor's _process_topics multi-destination path.

Covers the ONE code path the routing-decision tests (test_topics.py) and the
HTTP E2E (e2e_393) do not exercise directly: the actual multi-destination SEND
in `VideoProcessor._process_topics` — deliver to each unique destination once,
collapse duplicate destinations, filter when nothing matches, and skip
already-delivered destinations on a (crashed/retried) task so the user is never
double-posted. No real Telegram.
"""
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
    """Records sends as (chat, reply_to)."""

    def __init__(self):
        self.sent = []

    async def send_file(self, chat, media, *, caption, reply_to):
        self.sent.append((chat, reply_to))
        return True

    async def send_album(self, chat, media, *, caption, reply_to):
        self.sent.append((chat, reply_to))
        return True


def _msg(duration=60, text="hello"):
    return _A(id=5, chat_id=1001, date=datetime(2026, 5, 12, 10, 30), text=text,
              media="media", grouped_id=None,
              video=_A(duration=duration, size=1000, w=1920, h=1080))


def make_topics_proc(db, sink):
    ev = EventLog(db.conn)
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1", source_info=lambda sid: ("Chan", "ch"),
        sink=sink,
        topics_provider=lambda: (db.get_routing_mode(), db.list_topics()))


def _run(proc, client, q):
    async def run():
        t = q.claim(limit=1)[0]
        return await proc.process(client, q, t)
    return asyncio.run(run())


def test_topics_multi_destination_delivered_once_each(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="Kino", chat_id=-1001, forum_topic_id=11,
                    policy={"allow_video": True, "allow_photo": False})
    db.insert_topic(name="Archive", chat_id=-1002, forum_topic_id=22,
                    policy={"allow_video": True, "allow_photo": False})
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert set(c for c, _ in sink.sent) == {-1001, -1002}   # each dest once
    assert len(sink.sent) == 2
    assert db.is_sent(1001, 5) is True


def test_topics_duplicate_destination_collapsed(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="A", chat_id=-2001, forum_topic_id=9,
                    policy={"allow_video": True, "allow_photo": False})
    db.insert_topic(name="B", chat_id=-2001, forum_topic_id=9,
                    policy={"allow_video": True, "allow_photo": False})
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert len(sink.sent) == 1                    # collapsed to one destination
    assert sink.sent[0] == (-2001, 9)


def test_topics_no_match_filtered(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="Photos", chat_id=-3001, forum_topic_id=1,
                    policy={"allow_video": False, "allow_photo": True})
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "filtered"                       # nothing matches a video
    assert len(sink.sent) == 0


def test_topics_retry_skips_already_delivered(db):
    """A crashed/retried task must not re-send a destination that already got it."""
    db.set_routing_mode("topics")
    db.insert_topic(name="Kino", chat_id=-1001, forum_topic_id=11,
                    policy={"allow_video": True, "allow_photo": False})
    db.insert_topic(name="Archive", chat_id=-1002, forum_topic_id=22,
                    policy={"allow_video": True, "allow_photo": False})
    q = Queue(db.conn)
    tid, _ = q.enqueue(1001, 5)
    # simulate a prior attempt that already delivered -1001 and then failed
    q.set_delivered_dests(tid, ["-1001:11"])
    sink = FakeSink()
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert [c for c, _ in sink.sent] == [-1002]    # only the not-yet-sent dest
    assert sorted(q.get_delivered_dests(tid)) == ["-1001:11", "-1002:22"]


def test_topics_disabled_not_routed(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="Off", chat_id=-4001, forum_topic_id=1,
                    policy={"allow_video": True, "allow_photo": False})
    assert db.update_topic(1, enabled=False) is True
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "filtered"                        # no enabled topic to route to
    assert len(sink.sent) == 0


def test_legacy_mode_ignores_topics(db):
    """routing_mode=legacy (the default) must route via the 3.9.0 path, not Topics."""
    # a Topic that WOULD match a video exists, but legacy mode must ignore it
    db.insert_topic(name="Kino", chat_id=-9001, forum_topic_id=1,
                    policy={"allow_video": True, "allow_photo": False})
    db.create_category("C1", topic_id=7, min_seconds=0)
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = FakeSink()
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    # legacy path sends to TARGET_CHAT (-100) with the category topic (7),
    # NOT to the Topic's -9001 destination
    assert [c for c, _ in sink.sent] == [-100]
    assert [r for _, r in sink.sent] == [7]
