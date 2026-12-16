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


# ------------------------- Album delivery (D-357-2) -------------------------

class _AlbumMsg:
    """A message that exposes .media and .grouped_id (shape of a real album item)."""
    def __init__(self, i):
        self.id = i
        self.grouped_id = 42
        self._media = f"album-media-{i}"
        self.text = ""
        self.date = datetime(2026, 12, 5, 8, 0)
        self.video = _A(duration=90, size=1000, w=1920, h=1080)
    @property
    def media(self):
        return self._media


class _AlbumClient:
    """get_messages(ids=anchor) -> anchor msg; get_messages(ids=range) -> album."""
    def __init__(self, n=3):
        self.anchor = _AlbumMsg(1)
        self.album = [_AlbumMsg(i) for i in range(1, n + 1)]
    async def get_messages(self, peer, ids):
        if isinstance(ids, range):
            return self.album
        return self.anchor


class _AlbumSink:
    """Server-side recording album sink. raise_exc controls the failure mode."""
    def __init__(self, raise_exc=None, deliver_all=True, deliver_prefix=0):
        self.raise_exc = raise_exc
        self.deliver_all = deliver_all
        self.deliver_prefix = deliver_prefix
        self.delivery_counts = {}   # media -> times delivered (server truth)
        self.album_calls = 0
    def _rec(self, m):
        self.delivery_counts[m] = self.delivery_counts.get(m, 0) + 1
    async def send_file(self, chat, media, *, caption, reply_to):
        if self.raise_exc:
            raise self.raise_exc
        self._rec(media)
        return _SentMsg(9001)
    async def send_album(self, chat, media, *, caption, reply_to):
        self.album_calls += 1
        if self.raise_exc:
            if self.deliver_prefix:
                for m in media[:self.deliver_prefix]:
                    self._rec(m)
            raise self.raise_exc
        if self.deliver_all:
            for m in media:
                self._rec(m)
        return _SentMsg(9002)


def _album_proc(db, sink):
    ev = EventLog(db.conn)
    q = Queue(db.conn, eventlog=ev)
    from app.core.posts import PostStore
    proc = VideoProcessor(resolver=RuleResolver(db.conn), is_sent=db.is_sent,
                          mark_sent=db.mark_sent, events=ev, target_chat=-100,
                          category_of=lambda sid: 1, category_topic=lambda cid: 7,
                          category_name=lambda cid: "C1",
                          source_info=lambda sid: ("Chan", "ch"), sink=sink,
                          post_store=PostStore(db.conn))
    return proc, q, ev


def _canonical_album(db, n=3, grouped=42):
    """FR-03 P0: store the canonical composition the processor verifies."""
    from app.core.posts import PostStore
    msgs = [_AlbumMsg(i) for i in range(1, n + 1)]
    for m in msgs:
        m.grouped_id = grouped
    return PostStore(db.conn).capture_album(
        source_id=1001, origin_chat=1001, grouped_id=grouped, messages=msgs)


def test_album_full_success_delivers_once(db):
    db.create_category("C1", topic_id=7, min_seconds=0)
    _canonical_album(db)
    sink = _AlbumSink(deliver_all=True)
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(proc, _AlbumClient(3), q)
    assert st == "succeeded"
    assert all(v == 1 for v in sink.delivery_counts.values()), sink.delivery_counts
    assert len(ev.query(etype="video.delivered", source_id=1001)) == 1


def test_album_error_marks_unknown_no_blind_resend(db):
    """D-357-2: an album send failure -> delivery_unknown, NOT a blind re-send
    of the anchor (which produced a duplicate)."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    _canonical_album(db)
    sink = _AlbumSink(raise_exc=RuntimeError("timeout: ack lost"))
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(proc, _AlbumClient(3), q)
    assert st == "delivery_unknown"
    assert q.get(1)["status"] == "delivery_unknown"
    assert all(v <= 1 for v in sink.delivery_counts.values()), sink.delivery_counts
    assert len(ev.query(etype="video.retry", source_id=1001)) == 1
    assert len(ev.query(etype="video.delivery_failed", source_id=1001)) == 0
    assert len(ev.query(etype="video.delivered", source_id=1001)) == 0


def test_album_partial_failure_no_duplicate_anchor(db):
    """D-357-2 worst case: even a (non-atomic) partial delivery then error must
    NOT re-send the anchor -> no 2x."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    _canonical_album(db)
    sink = _AlbumSink(raise_exc=RuntimeError("partial"), deliver_prefix=1)
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(proc, _AlbumClient(3), q)
    assert st == "delivery_unknown"
    assert sink.delivery_counts.get("album-media-1", 0) == 1
    assert all(v <= 1 for v in sink.delivery_counts.values())


def test_album_unknown_result_no_unconditional_retry(db):
    """A lost confirmation must NOT trigger an unconditional resend; the task
    becomes delivery_unknown and claim() must not auto-reclaim it."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    _canonical_album(db)
    sink = _AlbumSink(raise_exc=TimeoutError("confirmation lost"), deliver_all=True)
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(proc, _AlbumClient(3), q)
    assert st == "delivery_unknown"
    assert all(v <= 1 for v in sink.delivery_counts.values())
    assert q.claim(worker_id="w", limit=1) == []


def test_album_floodwait_is_retry_not_unknown(db):
    """A FloodWait on an album = rejected before delivery -> safe retry, not
    delivery_unknown (mirrors single-video)."""
    from telethon.errors import FloodWaitError
    db.create_category("C1", topic_id=7, min_seconds=0)
    _canonical_album(db)
    sink = _AlbumSink(raise_exc=FloodWaitError(None, 30))
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(proc, _AlbumClient(3), q)
    assert st == "retry_wait"
    assert q.get(1)["status"] == "retry_wait"
    assert sink.delivery_counts == {}
    assert len(ev.query(etype="video.retry", source_id=1001)) == 1


def test_single_video_unaffected_by_album_fix(db):
    """Regression: the album fix must not break normal single-video delivery."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    sink = _AlbumSink()
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 5)  # grouped_id=None -> single path
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert len(ev.query(etype="video.delivered", source_id=1001)) == 1
    assert q.get(1)["status"] == "succeeded"


def test_single_video_transient_still_retry(db):
    """Regression: single-video transient error still -> retry (unchanged)."""
    sink = _AlbumSink(raise_exc=RuntimeError("boom"))
    db.create_category("C1", topic_id=7, min_seconds=0)
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 5)
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "retry_wait"
    assert len(ev.query(etype="video.retry", source_id=1001)) == 1
    assert len(ev.query(etype="video.delivery_failed", source_id=1001)) == 0


# ---------------------------------------------------------------------------
# 3.13.0 T2.1: an AMBIGUOUS single-send error (timeout / dropped connection /
# RPC 5xx) cannot prove Telegram's verdict — the request may have been
# delivered and only the ack was lost. Such tasks must go to
# delivery_unknown (operator confirms via verify-retry), NOT to retry_wait
# with a blind re-send (duplicate). Safe rejections stay retry_wait.
# (The album path already behaves this way — D-357-2; now the single path
# and the per-topic destination path match it.)
# ---------------------------------------------------------------------------

def test_single_video_timeout_marks_unknown_no_auto_reclaim(db):
    db.create_category("C1", topic_id=7, min_seconds=0)
    sink = _AlbumSink(raise_exc=TimeoutError("read timed out"))
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 5)
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "delivery_unknown"
    assert q.get(1)["status"] == "delivery_unknown"
    # No blind re-send: claim() must never auto-reclaim delivery_unknown.
    assert q.claim(limit=5) == []
    # Operator confirms the destination is clean -> explicit verify-retry.
    assert q.verify_and_retry(1) is True
    assert q.get(1)["status"] == "pending"
    clean = _AlbumSink()
    st2 = _run(make_processor(db, clean), FakeClient(_msg(duration=60)), q)
    assert st2 == "succeeded"
    assert clean.delivery_counts.get("media") == 1


def test_single_video_connection_error_marks_unknown(db):
    """Builtin ConnectionError (telethon raises it on drop/reset) ->
    delivery_unknown. (TimeoutError is tested separately — it is NOT a
    subclass of ConnectionError; the classifier lists both.)"""
    db.create_category("C1", topic_id=7, min_seconds=0)
    sink = _AlbumSink(raise_exc=ConnectionError("disconnected mid-send"))
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 5)
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "delivery_unknown"


def test_single_video_rpc_server_error_marks_unknown(db):
    """RPC 5xx: the server may have processed the request -> unknown."""
    from telethon.errors import ServerError
    db.create_category("C1", topic_id=7, min_seconds=0)
    sink = _AlbumSink(raise_exc=ServerError(500, "server error"))
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 5)
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "delivery_unknown"


def test_single_video_floodwait_still_retry(db):
    """FloodWait proves the request was NOT delivered -> retry_wait."""
    from telethon.errors import FloodWaitError
    db.create_category("C1", topic_id=7, min_seconds=0)
    sink = _AlbumSink(raise_exc=FloodWaitError(7))
    proc, q, ev = _album_proc(db, sink)
    q.enqueue(1001, 5)
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "retry_wait"
    assert q.get(1)["status"] == "retry_wait"


# ---------------------------------------------------------------------------
# 3.13.0 T1.1: an operator-edited post caption (caption_explicit=1) is
# delivered AS-IS (rendered by the post's own mode/template) — the rules
# never re-render it (FR-05.4). A post without an explicit caption follows
# the legacy rules path byte-for-byte (default unchanged).
# ---------------------------------------------------------------------------

class _CapSink:
    """Records (chat, caption) for the T1.1 caption assertions."""

    def __init__(self):
        self.sent = []

    async def send_file(self, chat, media, *, caption, reply_to):
        self.sent.append((chat, caption))
        return _SentMsg(9001)

    async def send_album(self, chat, media, *, caption, reply_to):
        self.sent.append((chat, caption))
        return _SentMsg(9002)


def _proc_with_store(db, sink, store):
    ev = EventLog(db.conn)
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1",
        source_info=lambda sid: ("Chan", "ch"), sink=sink, post_store=store)


def test_explicit_post_caption_wins_over_rules(db):
    from app.core.posts import PostStore
    store = PostStore(db.conn)
    db.create_category("C1", topic_id=7, min_seconds=0)
    res = RuleResolver(db.conn)
    res.save_source_rules(1001, {"caption_mode": "prepend",
                                 "caption_template": "From {source_title}"})
    p = store.capture_single(source_id=1001, origin_chat=1001,
                             origin_msg_id=5, message=_msg())
    p = store.set_caption(p.id, caption="{source_title}!", mode="replace",
                          template="{source_title}!")
    q = Queue(db.conn, eventlog=EventLog(db.conn))
    q.enqueue(1001, 5)
    sink = _CapSink()
    proc = _proc_with_store(db, sink, store)
    proc.resolver = res
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    # the explicit mask rendered with the context — NOT the rules' "From Chan"
    assert sink.sent[0][1] == "Chan!"


def test_non_explicit_post_uses_rules(db):
    """Default (caption_explicit=0): the rules path is unchanged."""
    from app.core.posts import PostStore
    store = PostStore(db.conn)
    db.create_category("C1", topic_id=7, min_seconds=0)
    res = RuleResolver(db.conn)
    res.save_source_rules(1001, {"caption_mode": "prepend",
                                 "caption_template": "From {source_title}"})
    store.capture_single(source_id=1001, origin_chat=1001,
                         origin_msg_id=5, message=_msg())
    q = Queue(db.conn, eventlog=EventLog(db.conn))
    q.enqueue(1001, 5)
    sink = _CapSink()
    proc = _proc_with_store(db, sink, store)
    proc.resolver = res
    st = _run(proc, FakeClient(_msg(duration=60)), q)
    assert st == "succeeded"
    assert sink.sent[0][1] == "From Chan\nhello"


def test_album_element_file_filter_refused_dead_letter(db):
    """FR-06 (data-integrity pass): an album element failing the category's
    file filters refuses the WHOLE send (permanent dead_letter with the exact
    element position/reason) — the same rule the route preview enforces."""
    db.create_category("C1", topic_id=7, min_seconds=0)
    db.conn.execute(
        "INSERT OR REPLACE INTO category_settings(category_id, file_exts) "
        "VALUES (1, 'mp4')")
    db.conn.commit()
    store = _canonical_album(db)  # canonical: ids 1..3
    # tag the messages with file metadata: id 3 is a .exe document
    bad = _AlbumMsg(3)
    bad.video = _A(duration=90, size=1000, w=1920, h=1080,
                   file_name="evil.exe", mime_type="application/x-msdownload")
    ok1 = _AlbumMsg(1)
    ok1.video = _A(duration=90, size=1000, w=1920, h=1080,
                   file_name="a.mp4", mime_type="video/mp4")
    ok2 = _AlbumMsg(2)
    ok2.video = _A(duration=90, size=1000, w=1920, h=1080,
                   file_name="b.mp4", mime_type="video/mp4")
    from app.core.posts import PostStore
    PostStore(db.conn).capture_album(source_id=1001, origin_chat=1001,
                                     grouped_id=42,
                                     messages=[ok1, ok2, bad])
    sink = _AlbumSink(deliver_all=True)
    proc, q, ev = _album_proc(db, sink)

    class _C(_AlbumClient):
        async def get_messages(self, peer, ids):
            album = [ok1, ok2, bad]
            if isinstance(ids, range):
                return album
            return ok1

    q.enqueue(1001, 1, grouped_id=42)
    st = _run(proc, _C(), q)
    assert st == "failed"
    # the task is dead-lettered (not retried, not succeeded) and NOTHING sent
    assert sink.delivery_counts == {}, sink.delivery_counts
    qrows = db.conn.execute(
        "SELECT status, last_error FROM queue").fetchall()
    assert len(qrows) == 1
    assert qrows[0]["status"] in ("dead_letter", "failed")
    assert "элемент №3" in (qrows[0]["last_error"] or "")
    assert "exe" in (qrows[0]["last_error"] or "")
