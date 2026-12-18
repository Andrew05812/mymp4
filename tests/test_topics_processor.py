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


class AlbumSink:
    """Separates single-file sends from album sends (records media list)."""

    def __init__(self):
        self.files = []
        self.albums = []   # (chat, [media...])

    async def send_file(self, chat, media, *, caption, reply_to):
        self.files.append(chat)
        return True

    async def send_album(self, chat, media, *, caption, reply_to):
        self.albums.append((chat, list(media)))
        return True


class AlbumFakeClient:
    """_fetch -> anchor (non-range); _fetch_album -> the grouped list (range)."""

    def __init__(self, anchor, album):
        self.anchor = anchor
        self.album = album

    async def get_messages(self, peer, ids=None):
        if isinstance(ids, range):
            return self.album
        return self.anchor


def _msg(duration=60, text="hello"):
    return _A(id=5, chat_id=1001, date=datetime(2026, 5, 12, 10, 30), text=text,
              media="media", grouped_id=None,
              video=_A(duration=duration, size=1000, w=1920, h=1080))


def make_topics_proc(db, sink):
    from app.core.posts import PostStore
    ev = EventLog(db.conn)
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1", source_info=lambda sid: ("Chan", "ch"),
        sink=sink, post_store=PostStore(db.conn),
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


def test_topics_album_sent_intact_to_each_destination(db):
    """An album matching several Topics is sent ONCE per destination, intact
    (never split into per-file sends, never re-fetched per destination)."""
    db.set_routing_mode("topics")
    db.insert_topic(name="Kino", chat_id=-5001, forum_topic_id=11,
                    policy={"allow_video": True, "allow_photo": False})
    db.insert_topic(name="Archive", chat_id=-5002, forum_topic_id=22,
                    policy={"allow_video": True, "allow_photo": False})
    # FR-03 P0: canonical composition stored for verification
    from app.core.posts import PostStore as _PS
    _cmsgs = [_A(id=i, chat_id=1001, date=datetime(2026, 5, 12, 10, 30),
                 text="album", media=f"m{i}", grouped_id=777,
                 video=_A(duration=60, size=1000, w=1920, h=1080))
              for i in (5, 6, 7)]
    _PS(db.conn).capture_album(source_id=1001, origin_chat=1001,
                               grouped_id=777, messages=_cmsgs)
    q = Queue(db.conn)
    q.enqueue(1001, 5, grouped_id=777)
    album = [_A(id=i, grouped_id=777, media=f"m{i}") for i in (5, 6, 7)]
    anchor = _A(id=5, chat_id=1001, date=datetime(2026, 5, 12, 10, 30),
                text="album", media="m5", grouped_id=777,
                video=_A(duration=60, size=1000, w=1920, h=1080))
    sink = AlbumSink()
    st = _run(make_topics_proc(db, sink), AlbumFakeClient(anchor, album), q)
    assert st == "succeeded"
    # exactly one send_album per destination (2), no per-file sends
    assert len(sink.albums) == 2 and len(sink.files) == 0
    assert set(c for c, _ in sink.albums) == {-5001, -5002}
    # the SAME full 3-media album went to every destination (intact)
    for _chat, media in sink.albums:
        assert media == ["m5", "m6", "m7"]


# ---------------------------------------------------------------------------
# 3.13.0 T2.1: multi-Topic send — an ambiguous error (timeout) on destination
# N must not silently re-run the whole batch: task -> delivery_unknown,
# already-delivered destinations are recorded, operator verify-retry re-sends
# ONLY what was not confirmed.
# ---------------------------------------------------------------------------

class _DestFailingSink:
    """Succeeds on every destination except fail_chat (fail_chat=None: all OK)."""

    def __init__(self, fail_chat=None, exc=None):
        self.fail_chat = fail_chat
        self.exc = exc
        self.chats = []

    async def send_file(self, chat, media, *, caption, reply_to):
        if chat == self.fail_chat:
            raise self.exc
        self.chats.append(chat)
        return True

    async def send_album(self, chat, media, *, caption, reply_to):
        if chat == self.fail_chat:
            raise self.exc
        self.chats.append(chat)
        return True


def test_topics_dest_timeout_marks_unknown_partial_kept(db):
    db.set_routing_mode("topics")
    db.create_category("C1", topic_id=7, min_seconds=0)
    db.insert_topic(name="T1", chat_id=-1001, forum_topic_id=11,
                    policy={"allow_video": True})
    db.insert_topic(name="T2", chat_id=-1002, forum_topic_id=22,
                    policy={"allow_video": True})
    q = Queue(db.conn)
    q.enqueue(1001, 5)
    sink = _DestFailingSink(fail_chat=-1002, exc=TimeoutError("ack lost"))
    st = _run(make_topics_proc(db, sink), FakeClient(_msg(duration=60)), q)
    assert st == "delivery_unknown"
    got = q.get_delivered_dests(1)
    assert Queue._dest_key(-1001, 11) in got        # first dest recorded
    assert Queue._dest_key(-1002, 22) not in got    # second dest unconfirmed
    assert q.claim(limit=5) == []                   # never auto-reclaimed
    # Operator verify-retry: only the unconfirmed destination is re-sent.
    assert q.verify_and_retry(1) is True
    clean = _DestFailingSink(fail_chat=None)
    st2 = _run(make_topics_proc(db, clean), FakeClient(_msg(duration=60)), q)
    assert st2 == "succeeded"
    assert clean.chats == [-1002]
    assert db.is_sent(1001, 5) is True


# ---------------------------------------------------------------------------
# 3.13.0 T1.1: an explicit post caption wins over the per-Topic policies too
# (FR-05.4: the operator's edited description is never re-rendered by the
# routing layer).
# ---------------------------------------------------------------------------

class _CaptionSink:
    """Records (chat, caption) so the delivered caption can be asserted."""

    def __init__(self):
        self.sends = []

    async def send_file(self, chat, media, *, caption, reply_to):
        self.sends.append((chat, caption))
        return True

    async def send_album(self, chat, media, *, caption, reply_to):
        self.sends.append((chat, caption))
        return True


def test_explicit_post_caption_wins_over_topic_policy(db):
    db.set_routing_mode("topics")
    db.create_category("C1", topic_id=7, min_seconds=0)
    db.insert_topic(name="T1", chat_id=-1001, forum_topic_id=11,
                    policy={"allow_video": True, "caption_mode": "prepend",
                            "caption_template": "T:{source_title}"})
    from app.core.posts import PostStore
    store = PostStore(db.conn)
    p = store.capture_single(source_id=1001, origin_chat=1001,
                             origin_msg_id=5, message=_msg())
    p = store.set_caption(p.id, caption="EXPLICIT", mode="replace")
    q = Queue(db.conn, eventlog=EventLog(db.conn))
    q.enqueue(1001, 5)
    sink = _CaptionSink()
    ev = EventLog(db.conn)
    proc = VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1",
        source_info=lambda sid: ("Chan", "ch"), sink=sink,
        post_store=store,
        topics_provider=lambda: (db.get_routing_mode(), db.list_topics()))
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert sink.sends == [(-1001, "EXPLICIT")]
