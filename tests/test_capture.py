"""Tests for real post capture from the message flow (3.7.1).

Covers: every content type is captured (not just videos), albums are buffered
and flushed as ONE post in message-id order (even when items arrive out of
order / not simultaneously), re-capture is idempotent, real file_ids are stored
for the Mini App's thumbnails, and the media-group cap is enforced.

The async album buffering is driven with ``album_timeout=0`` (synchronous flush
via ``call_soon``) so the tests are deterministic.
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from app.core.capture import MAX_ALBUM_ITEMS, PostCapture
from app.core.db import Database
from app.core.posts import KIND_ALBUM, KIND_PHOTO, KIND_TEXT, KIND_VIDEO, PostStore


class FakeMedia:
    def __init__(self, id_, size=1234, file_name=None, mime_type="image/jpeg"):
        self.id = id_
        self.size = size
        self.file_name = file_name
        self.mime_type = mime_type


class FakeMsg:
    def __init__(self, id_, *, chat_id=-100, text="", photo=None, video=None,
                 document=None, grouped_id=None, gif=False, video_note=None):
        self.id = id_
        self.chat_id = chat_id
        self.text = text
        self.photo = photo
        self.video = video
        self.document = document
        self.grouped_id = grouped_id
        self.gif = gif
        self.video_note = video_note
        self.animation = None
        self.message = text


@pytest.fixture
def store(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "c.db"))
    Database(conn)
    yield PostStore(conn)
    conn.close()


def _cap(store, **kw):
    kw.setdefault("album_timeout", 0)  # synchronous flush for determinism
    return PostCapture(store, **kw)


def test_every_content_type_is_captured(store):
    """The library now reflects all content types, not only forwarded videos."""
    async def go():
        cap = _cap(store)
        photo = await cap.on_message(FakeMsg(1, photo=FakeMedia("ph1")), source_id=1)
        video = await cap.on_message(FakeMsg(2, video=FakeMedia("vid1")), source_id=1)
        doc = await cap.on_message(FakeMsg(3, document=FakeMedia("doc1", file_name="a.pdf")),
                                   source_id=1)
        link = await cap.on_message(FakeMsg(4, text="смотри https://example.com/x"), source_id=1)
        text = await cap.on_message(FakeMsg(5, text="просто текст"), source_id=1)
        return photo, video, doc, link, text
    photo, video, doc, link, text = asyncio.run(go())
    assert photo.kind == KIND_PHOTO
    assert video.kind == KIND_VIDEO
    assert doc.kind == "document" and doc.items[0]["file_name"] == "a.pdf"
    assert link.kind == "link"
    assert text.kind == KIND_TEXT
    # each single post now carries a real media item (or none for link/text)
    assert photo.items[0]["file_id"] == "ph1"
    assert video.items[0]["file_id"] == "vid1"


def test_album_buffered_then_one_post(store):
    """Two items of the same group become ONE album post, in id order."""
    async def go():
        cap = _cap(store)
        await cap.on_message(FakeMsg(11, photo=FakeMedia("a1"), grouped_id=1), source_id=1)
        # still gathering -> not captured yet
        assert cap.pending_groups() == [(1, 1, 1)]
        await cap.on_message(FakeMsg(12, photo=FakeMedia("a2"), grouped_id=1), source_id=1)
        await asyncio.sleep(0)  # let the settle timer fire
    asyncio.run(go())
    posts = store.list_for_source(1, kind=KIND_ALBUM)
    assert len(posts) == 1
    album = posts[0]
    assert album.grouped_id == 1
    assert [it["pos"] for it in album.items] == [1, 2]
    assert [it["file_id"] for it in album.items] == ["a1", "a2"]
    # caption taken from the first item that has one
    assert album.kind == KIND_ALBUM


def test_album_out_of_order_is_sorted(store):
    """Items may arrive out of order; the album is stored in id order."""
    async def go():
        cap = _cap(store)
        await cap.on_message(FakeMsg(22, photo=FakeMedia("z2"), grouped_id=2), source_id=1)
        await cap.on_message(FakeMsg(20, photo=FakeMedia("y0"), grouped_id=2), source_id=1)
        await cap.on_message(FakeMsg(21, photo=FakeMedia("x1"), grouped_id=2), source_id=1)
        await asyncio.sleep(0)
    asyncio.run(go())
    album = store.list_for_source(1, kind=KIND_ALBUM)[0]
    assert [it["origin_msg_id"] for it in album.items] == [20, 21, 22]
    assert [it["file_id"] for it in album.items] == ["y0", "x1", "z2"]


def test_album_redelivery_is_idempotent(store):
    async def go():
        cap = _cap(store)
        for _ in range(2):  # simulate a duplicate delivery of the whole group
            await cap.on_message(FakeMsg(31, photo=FakeMedia("b1"), grouped_id=3), source_id=1)
            await cap.on_message(FakeMsg(32, photo=FakeMedia("b2"), grouped_id=3), source_id=1)
            await asyncio.sleep(0)
    asyncio.run(go())
    albums = store.list_for_source(1, kind=KIND_ALBUM)
    assert len(albums) == 1
    assert len(albums[0].items) == 2  # no duplicated items


def test_album_recapture_returns_same_post(store):
    async def go():
        cap = _cap(store)
        await cap.on_message(FakeMsg(41, photo=FakeMedia("c1"), grouped_id=4), source_id=1)
        await asyncio.sleep(0)
        first = store.list_for_source(1, kind=KIND_ALBUM)[0]
        # re-capture the same group later (idempotent)
        cap.store.capture_album(source_id=1, origin_chat=-100, grouped_id=4,
                                messages=[FakeMsg(41, photo=FakeMedia("c1")),
                                          FakeMsg(42, photo=FakeMedia("c2"))])
        second = store.list_for_source(1, kind=KIND_ALBUM)[0]
    asyncio.run(go())
    albums = store.list_for_source(1, kind=KIND_ALBUM)
    assert len(albums) == 1  # still one post


def test_album_group_cap_enforced(store):
    """FR-03 (product-completion): an over-cap group is NEVER truncated.
    Every item is kept in the album post, and the anomaly is journalled in
    the intake journal (stage album_overflow) with the group diagnostics."""
    from app.core.intake import IntakeErrorStore
    intake = IntakeErrorStore(store.conn)

    async def go():
        cap = _cap(store, intake_store=intake)
        for i in range(MAX_ALBUM_ITEMS + 5):
            await cap.on_message(FakeMsg(100 + i, photo=FakeMedia(f"d{i}"),
                                         grouped_id=5), source_id=1)
        await asyncio.sleep(0)
    asyncio.run(go())
    album = store.list_for_source(1, kind=KIND_ALBUM)[0]
    assert len(album.items) == MAX_ALBUM_ITEMS + 5  # nothing silently dropped
    # the anomaly is visible to the operator, once (dedup), with diagnostics
    errs = intake.list()
    overflow = [e for e in errs if e["stage"] == "album_overflow"]
    assert len(overflow) == 1  # ONE entry per group (dedup), count stays current
    assert overflow[0]["error_text"].startswith("album group has 15 items")


def test_documents_store_name_and_size(store):
    async def go():
        cap = _cap(store)
        await cap.on_message(FakeMsg(50, document=FakeMedia("doc9", size=2048,
                                                            file_name="report.pdf")),
                             source_id=1)
    asyncio.run(go())
    p = store.get(store.list_for_source(1)[0].id)
    assert p.items[0]["file_name"] == "report.pdf"
    assert p.items[0]["file_size"] == 2048
    assert p.items[0]["file_id"] == "doc9"


def test_flush_all_clears_pending(store):
    async def go():
        cap = _cap(store)
        await cap.on_message(FakeMsg(61, photo=FakeMedia("e1"), grouped_id=6), source_id=1)
        assert cap.pending_groups()
        # force-flush before the natural timer (shutdown path)
        cap.flush_all()
        assert not cap.pending_groups()
    asyncio.run(go())
    assert len(store.list_for_source(1, kind=KIND_ALBUM)) == 1
