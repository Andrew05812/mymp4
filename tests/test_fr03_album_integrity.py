"""FR-03 (product-completion) — album integrity across ALL processing paths.

Invariants proven here (task §3.2/§3.3/§3.6):
- no element is ever silently dropped (capture keeps EVERY item, even in an
  over-cap anomalous group);
- the automatic paths (legacy + topics) never truncate >10 groups and never
  send an album with missing media — permanent dead_letter with diagnostics;
- a failed album fetch is NEVER downgraded to a single send (item loss);
- capture is idempotent, order-preserving and merge-safe on re-delivery;
- an async flush failure reaches the operator via the intake journal;
- manual custom forward returns 409 with exact counts/positions instead of
  delivering an incomplete group.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime

import pytest

from app.core.capture import MAX_ALBUM_ITEMS, PostCapture
from app.core.events import EventLog
from app.core.intake import IntakeErrorStore
from app.core.posts import KIND_ALBUM, PostStore
from app.core.processor import VideoProcessor
from app.core.queue import Queue, STATUS_DEAD_LETTER, STATUS_RETRY
from app.core.rules import RuleResolver


class _A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _amsg(i: int, *, grouped: int = 42, media: str | None = "auto") -> _A:
    return _A(id=i, chat_id=1001, grouped_id=grouped,
              date=datetime(2026, 12, 1, 10, 0), text="",
              media=f"m{i}" if media == "auto" else media,
              # video attrs so the default rules classify the anchor as a
              # qualifying video (same shape as test_processor._AlbumMsg)
              video=_A(duration=90, size=1000, w=1920, h=1080))


class AlbumClient:
    """anchor fetch (int id) + group fetch (range). album may be an Exception
    to simulate a fetch failure."""

    def __init__(self, anchor, album):
        self.anchor = anchor
        self.album = album

    async def get_messages(self, peer, ids=None):
        if isinstance(ids, range):
            if isinstance(self.album, Exception):
                raise self.album
            return self.album
        return self.anchor


class RecSink:
    def __init__(self):
        self.albums: list[list] = []
        self.files: list = []

    async def send_album(self, chat, media, *, caption, reply_to=None):
        self.albums.append(list(media))
        return _A(id=9001)

    async def send_file(self, chat, media, *, caption, reply_to=None):
        self.files.append(media)
        return _A(id=9002)


def _proc(db, sink, *, topics=False, post_store=None):
    ev = EventLog(db.conn)
    kw = {}
    if topics:
        kw["topics_provider"] = lambda: (db.get_routing_mode(), db.list_topics())
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=ev, target_chat=-100,
        category_of=lambda sid: 1, category_topic=lambda cid: 7,
        category_name=lambda cid: "C1", source_info=lambda sid: ("Chan", "ch"),
        sink=sink, post_store=post_store, **kw)


def _canonical(db, n, *, grouped=42):
    """FR-03 P0: store the canonical composition the send paths verify
    against (capture_album is the ONE canonical writer)."""
    msgs = [_amsg(i, grouped=grouped) for i in range(1, n + 1)]
    return PostStore(db.conn).capture_album(
        source_id=1001, origin_chat=1001, grouped_id=grouped, messages=msgs)


def _run(proc, client, q):
    async def run():
        t = q.claim(limit=1)[0]
        return await proc.process(client, q, t)
    return asyncio.run(run())


def _setup_topics(db):
    db.set_routing_mode("topics")
    db.insert_topic(name="Albums", chat_id=-1001, forum_topic_id=11,
                    policy={"allow_video": True, "allow_photo": True,
                            "allow_album": True, "allow_document": True,
                            "allow_text": True})


# --------------------------------------------------------------------------
# automatic paths: full 2/5/10 albums, order preserved, exactly once
# --------------------------------------------------------------------------

@pytest.mark.parametrize("n", [2, 5, 10])
def test_legacy_sends_full_album(db, n):
    db.create_category("C1", topic_id=7, min_seconds=0)
    _canonical(db, n)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(i) for i in range(1, n + 1)]
    st = _run(_proc(db, sink, post_store=PostStore(db.conn)),
              AlbumClient(album[0], album), q)
    assert st == "succeeded"
    assert len(sink.albums) == 1
    assert sink.albums[0] == [f"m{i}" for i in range(1, n + 1)]  # order!
    assert sink.files == []


@pytest.mark.parametrize("n", [2, 5, 10])
def test_topics_sends_full_album(db, n):
    _setup_topics(db)
    _canonical(db, n)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(i) for i in range(1, n + 1)]
    st = _run(_proc(db, sink, topics=True, post_store=PostStore(db.conn)),
              AlbumClient(album[0], album), q)
    assert st == "succeeded"
    assert len(sink.albums) == 1
    assert sink.albums[0] == [f"m{i}" for i in range(1, n + 1)]


# --------------------------------------------------------------------------
# anomalous (>10) and broken groups: permanent dead_letter, NEVER sent
# --------------------------------------------------------------------------

@pytest.mark.parametrize("topics", [False, True])
def test_over_cap_group_is_dead_letter_not_truncated(db, topics):
    if topics:
        _setup_topics(db)
    _canonical(db, 11)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(i) for i in range(1, 12)]  # 11 items — anomalous
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(album[0], album), q)
    assert st == "failed"
    row = q.get(1)
    assert row["status"] == STATUS_DEAD_LETTER
    assert "11 items" in (row["last_error"] or "")
    assert sink.albums == [] and sink.files == []


@pytest.mark.parametrize("topics", [False, True])
def test_missing_media_is_dead_letter_never_partial(db, topics):
    if topics:
        _setup_topics(db)
    _canonical(db, 3)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(1), _amsg(2, media=None), _amsg(3)]
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(album[0], album), q)
    assert st == "failed"
    row = q.get(1)
    assert row["status"] == STATUS_DEAD_LETTER
    assert "without media" in (row["last_error"] or "")
    assert sink.albums == [] and sink.files == []


@pytest.mark.parametrize("topics", [False, True])
def test_fetch_failure_refuses_single_send(db, topics):
    """A failed group fetch must NOT downgrade to sending the anchor alone."""
    if topics:
        _setup_topics(db)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(_proc(db, sink),
              AlbumClient(_amsg(1), RuntimeError("net down")), q)
    assert st == "retry_wait"
    assert q.get(1)["status"] == STATUS_RETRY
    assert "single-send substitution refused" in (q.get(1)["last_error"] or "")
    assert sink.albums == [] and sink.files == []


@pytest.mark.parametrize("topics", [False, True])
def test_incomplete_group_siblings_gone_refuses(db, topics):
    """FR-03 P0 contract: the canonical composition says 3 items; only the
    anchor is fetchable -> PERMANENT dead_letter naming the missing ids.
    The sink never sees a partial album and nothing is marked delivered."""
    if topics:
        _setup_topics(db)
    _canonical(db, 3)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(_amsg(1), [_amsg(1)]), q)
    assert st == "failed"
    row = q.get(1)
    assert row["status"] == STATUS_DEAD_LETTER
    err = row["last_error"] or ""
    assert "incomplete" in err and "missing message ids [2, 3]" in err
    assert sink.albums == [] and sink.files == []
    # not delivered: no succeeded task, no ledger entry
    assert db.is_sent(1001, 1) in (False, None)


# --------------------------------------------------------------------------
# capture: order, duplicates, re-delivery, late item, flush failure journal
# --------------------------------------------------------------------------

class _FMsg:
    def __init__(self, i, grouped=42):
        self.id = i
        self.chat_id = -100
        self.grouped_id = grouped
        self.text = ""
        self.photo = _A(id="ph", file_size=10)
        self.video = None
        self.document = None
        self.gif = False
        self.video_note = None
        self.animation = None


def _cap(store, intake=None):
    return PostCapture(store, album_timeout=0, intake_store=intake)


def _feed(coro):
    asyncio.run(coro)


def test_capture_out_of_order_and_duplicate_items(db):
    store = PostStore(db.conn)
    cap = _cap(store)

    async def go():
        for i in (3, 1, 2, 1):  # out of order + a re-delivered item
            await cap.on_message(_FMsg(i), source_id=1001)
        await asyncio.sleep(0)
    _feed(go())
    posts = [p for p in store.list_for_source(1001, kind=KIND_ALBUM)]
    assert len(posts) == 1
    items = posts[0].items
    assert [it["origin_msg_id"] for it in items] == [1, 2, 3]  # ordered, no dup


def test_capture_group_redelivery_is_idempotent(db):
    store = PostStore(db.conn)
    cap = _cap(store)

    async def go():
        for i in (1, 2, 3):
            await cap.on_message(_FMsg(i), source_id=1001)
        await asyncio.sleep(0)
        for i in (1, 2, 3):  # the WHOLE group re-delivered
            await cap.on_message(_FMsg(i), source_id=1001)
        await asyncio.sleep(0)
    _feed(go())
    posts = store.list_for_source(1001, kind=KIND_ALBUM)
    assert len(posts) == 1
    assert len(posts[0].items) == 3


def test_capture_late_item_merges_not_replaces(db):
    store = PostStore(db.conn)
    cap = _cap(store)

    async def go():
        await cap.on_message(_FMsg(1), source_id=1001)
        await asyncio.sleep(0)          # first flush (partial)
        await cap.on_message(_FMsg(2), source_id=1001)
        await asyncio.sleep(0)          # late sibling -> merge into the post
    _feed(go())
    posts = store.list_for_source(1001, kind=KIND_ALBUM)
    assert len(posts) == 1              # ONE canonical album post
    assert [it["origin_msg_id"] for it in posts[0].items] == [1, 2]


def test_capture_overflow_keeps_all_and_journals(db):
    store = PostStore(db.conn)
    intake = IntakeErrorStore(db.conn)
    cap = _cap(store, intake)

    async def go():
        for i in range(1, MAX_ALBUM_ITEMS + 3):
            await cap.on_message(_FMsg(i), source_id=1001)
        await asyncio.sleep(0)
    _feed(go())
    posts = store.list_for_source(1001, kind=KIND_ALBUM)
    assert len(posts[0].items) == MAX_ALBUM_ITEMS + 2  # nothing dropped
    errs = [e for e in intake.list() if e["stage"] == "album_overflow"]
    assert len(errs) == 1
    import json
    assert json.loads(errs[0]["detail"])["item_count"] == MAX_ALBUM_ITEMS + 2


def test_flush_failure_is_journalled(db):
    store = PostStore(db.conn)
    intake = IntakeErrorStore(db.conn)

    class BoomStore(PostStore):
        def capture_album(self, **kw):
            raise RuntimeError("db on fire")

    cap = PostCapture(BoomStore(db.conn), album_timeout=0, intake_store=intake)

    async def go():
        await cap.on_message(_FMsg(7), source_id=1001)
        await asyncio.sleep(0)
    _feed(go())
    errs = [e for e in intake.list() if e["stage"] == "capture"]
    assert len(errs) == 1
    assert "db on fire" in errs[0]["error_text"]
    import json
    assert json.loads(errs[0]["detail"])["phase"] == "flush"


# --------------------------------------------------------------------------
# manual custom forward: 409 with exact counts, never an incomplete group
# --------------------------------------------------------------------------

def _album_env(tmp_path, n=3):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from test_3101 import _env  # reuse the real app wiring fixture

    env = _env(tmp_path)
    msgs = [_FMsg(600 + i) for i in range(n)]
    post = PostStore(env["conn"]).capture_album(
        source_id=100, origin_chat=-1000, grouped_id=77, messages=msgs)
    return env, post


def test_manual_forward_complete_album_sends_all(tmp_path):
    env, post = _album_env(tmp_path, n=3)
    d, c = env["db"], env["client"]
    tid = d.insert_topic(name="Al", chat_id=-500, forum_topic_id=3,
                         policy={"allow_album": True})
    r = c.post("/api/forward-post",
               json={"post_id": post.id, "dest_channel": 0,
                     "dest_topic": tid, "mode": "custom"}, headers=env["H"]) \
        if "H" in env else None
    if r is None:
        from test_3101 import H
        r = c.post("/api/forward-post",
                   json={"post_id": post.id, "dest_channel": 0,
                         "dest_topic": tid, "mode": "custom"}, headers=H())
    assert r.status_code == 200, r.text
    sends = [s for s in env["tg"].sends if s[0] == "file"]
    assert len(sends) == 1
    assert len(sends[0][2]) == 3  # ALL items in ONE media group


def test_manual_forward_missing_item_is_409(tmp_path):
    env, post = _album_env(tmp_path, n=3)
    from test_3101 import H
    # the source lost item #601 — the group is incomplete. Patch the SAME
    # fake the app already holds (register_ops captured it by reference).
    tg = env["tg"]
    _orig = tg.get_messages

    async def _partial_get(chat, ids=None):
        full = await _orig(chat, ids)
        return [m for m in full if getattr(m, "id", None) != 601]
    tg.get_messages = _partial_get
    d, c = env["db"], env["client"]
    tid = d.insert_topic(name="Al", chat_id=-500, forum_topic_id=3,
                         policy={"allow_album": True})
    r = c.post("/api/forward-post",
               json={"post_id": post.id, "dest_channel": 0,
                     "dest_topic": tid, "mode": "custom"}, headers=H())
    assert r.status_code == 409
    assert "1 of 3" in r.json()["detail"]
    assert [s for s in tg.sends if s[0] == "file"] == []  # nothing was sent

# --------------------------------------------------------------------------
# FR-03 P0 (data-integrity pass): canonical-composition comparison —
# expected=[1,2,3] fetched=[1,3] and every sibling case must be refused
# --------------------------------------------------------------------------

@pytest.mark.parametrize("topics", [False, True])
@pytest.mark.parametrize("expected_n, fetched_n",
                         [(3, 2), (5, 4), (10, 9)])
def test_partial_fetch_against_canonical_is_refused(db, topics,
                                                    expected_n, fetched_n):
    """The regression from the data-integrity task: Telegram returns
    fetched_n < expected_n items — every one with media. The stored
    composition must catch it; send_album/send_file must never run."""
    if topics:
        _setup_topics(db)
    _canonical(db, expected_n)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    fetched = [_amsg(i) for i in range(1, fetched_n + 1)]
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(fetched[0], fetched), q)
    assert st == "failed"
    row = q.get(1)
    assert row["status"] == STATUS_DEAD_LETTER
    err = row["last_error"] or ""
    missing = list(range(fetched_n + 1, expected_n + 1))
    assert f"missing message ids {missing}" in err
    assert f"stored composition has {expected_n} items" in err
    assert sink.albums == [] and sink.files == []


@pytest.mark.parametrize("topics", [False, True])
def test_duplicate_fetched_ids_are_deduped_then_compared(db, topics):
    """A duplicated delivery of one item is safely de-duplicated BEFORE the
    comparison: canonical 2 + fetched [1,1,2] is a COMPLETE group."""
    if topics:
        _setup_topics(db)
    _canonical(db, 2)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    fetched = [_amsg(1), _amsg(1), _amsg(2)]
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(fetched[0], fetched), q)
    assert st == "succeeded"
    assert len(sink.albums) == 1
    assert len(sink.albums[0]) == 2


@pytest.mark.parametrize("topics", [False, True])
def test_foreign_group_member_with_media_is_reconciled(db, topics):
    """3.15.2 (prod journal 23.12.2026): Telegram lets the source EDIT a sent
    album — the fetched group can be a strict SUPERSET of the stored
    composition (task 1298/1299 dead-lettered on exactly this). When every
    extra member really carries media, the canonical store is reconciled
    with the idempotent capture_album() merge and the CURRENT full group is
    sent — an edited album must not be silently lost."""
    if topics:
        _setup_topics(db)
    _canonical(db, 2)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    fetched = [_amsg(1), _amsg(2), _amsg(77)]
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(fetched[0], fetched), q)
    assert st == "succeeded", q.get(1)["last_error"]
    assert len(sink.albums) == 1
    assert len(sink.albums[0]) == 3          # the reconciled full group
    # the canonical composition now describes the current truth
    canon = PostStore(db.conn).get_by_grouped_id(1001, 42)
    assert sorted(it["origin_msg_id"] for it in canon.items) == [1, 2, 77]


@pytest.mark.parametrize("topics", [False, True])
def test_foreign_group_member_without_media_is_refused(db, topics):
    """An extra member with NO media cannot be reconciled into a sendable
    album — the permanent refusal stands."""
    if topics:
        _setup_topics(db)
    _canonical(db, 2)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    fetched = [_amsg(1), _amsg(2), _amsg(77, media=None)]
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(fetched[0], fetched), q)
    assert st == "failed"
    err = q.get(1)["last_error"] or ""
    assert "not part of the stored composition" in err and "[77]" in err
    assert sink.albums == [] and sink.files == []


@pytest.mark.parametrize("topics", [False, True])
def test_missing_post_store_refuses_without_guessing(db, topics):
    """No PostStore wired -> the composition is UNKNOWN; the group is never
    sent on assumption (bounded retry, then dead_letter)."""
    if topics:
        _setup_topics(db)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(1), _amsg(2)]
    st = _run(_proc(db, sink, topics=topics),  # NO post_store
              AlbumClient(album[0], album), q)
    assert st == "retry_wait"
    assert q.get(1)["status"] == STATUS_RETRY
    assert "cannot be verified" in (q.get(1)["last_error"] or "")
    assert sink.albums == [] and sink.files == []


@pytest.mark.parametrize("topics", [False, True])
def test_unknown_canonical_composition_refuses(db, topics):
    """The group was never canonically captured -> refuse (unknown), never
    presume completeness."""
    if topics:
        _setup_topics(db)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(1), _amsg(2)]
    st = _run(_proc(db, sink, topics=topics, post_store=PostStore(db.conn)),
              AlbumClient(album[0], album), q)
    assert st == "retry_wait"
    assert "no canonical album composition" in (q.get(1)["last_error"] or "")
    assert sink.albums == [] and sink.files == []


def test_topics_two_destinations_each_get_full_verified_set(db):
    """Two matching destinations each receive the SAME verified complete set
    (one canonical composition check per task, sent intact everywhere)."""
    db.set_routing_mode("topics")
    for i in (1, 2):
        db.insert_topic(name=f"T{i}", chat_id=-1000 - i, forum_topic_id=i,
                        policy={"allow_video": True, "allow_album": True,
                                "allow_photo": True})
    _canonical(db, 3)
    sink = RecSink()
    q = Queue(db.conn)
    q.enqueue(1001, 1, grouped_id=42)
    album = [_amsg(i) for i in (1, 2, 3)]
    st = _run(_proc(db, sink, topics=True, post_store=PostStore(db.conn)),
              AlbumClient(album[0], album), q)
    assert st == "succeeded"
    # every matching destination received the SAME verified complete set
    assert sink.albums == [["m1", "m2", "m3"], ["m1", "m2", "m3"]]
