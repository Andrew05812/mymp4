"""3.15.3 owner-UI batch — backend contracts.

Covers the three backend pieces the owner's UI batch depends on:

1. «Только опубликованные» posts filter — the SAME queue verdict decides
   (``queue.publication_for`` + the ``published_only`` SQL filter), so the
   catalog can never claim a post is published when the queue disagrees.
2. The queue list accepts a COMMA-SEPARATED status list («только ошибки»
   view = dead_letter,failed,delivery_unknown in ONE consistent page).
3. A single video is delivered as an album «кадр + видео» (frame FIRST as a
   separate photo) — and frame generation is strictly best-effort: any
   failure falls back to the historical plain-video send.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from app.core.events import EventLog
from app.core.processor import VideoProcessor
from app.core.queue import Queue
from app.core.rules import RuleResolver

SRC = -1001234567890


class _A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


# -- 1/2. queue publication verdict + filters --------------------------------

def _insert_post(conn, post_id=1, msg_id=500, source_id=SRC):
    conn.execute(
        "INSERT INTO posts(id, source_id, account_id, origin_chat, origin_msg_id,"
        " grouped_id, kind, media_type, caption_mode, ts)"
        " VALUES(?,?,?,?,?,NULL,'video','video','keep',?)",
        (post_id, source_id, None, source_id, msg_id, 1.0))
    conn.commit()


def test_publication_for_is_none_without_a_succeeded_task(db):
    q = Queue(db.conn)
    q.enqueue(SRC, 500, media_type="video")
    assert q.publication_for(SRC, 500) is None


def test_publication_for_returns_destination_and_delivered_id(db):
    q = Queue(db.conn)
    q.enqueue(SRC, 500, media_type="video")
    task = q.claim(limit=1)[0]
    q.complete(int(task["id"]), destination=-100999, delivered_msg_id=77)
    pub = q.publication_for(SRC, 500)
    assert pub is not None
    assert pub["status"] == "succeeded"
    assert pub["destination"] == -100999
    assert pub["delivered_msg_id"] == 77


def test_published_only_filter_uses_the_queue_verdict(db):
    from app.core.posts import PostStore
    _insert_post(db.conn, post_id=1, msg_id=500)
    _insert_post(db.conn, post_id=2, msg_id=501)
    q = Queue(db.conn)
    q.enqueue(SRC, 500, media_type="video")
    task = q.claim(limit=1)[0]
    q.complete(int(task["id"]), destination=-100999, delivered_msg_id=77)
    # 501 stays pending -> not published
    q.enqueue(SRC, 501, media_type="video")
    store = PostStore(db.conn)
    all_ids = sorted(p.id for p in store.list_posts())
    assert all_ids == [1, 2]
    assert store.count_posts() == 2
    pub = store.list_posts(published_only=True)
    assert [p.id for p in pub] == [1]
    assert store.count_posts(published_only=True) == 1
    # the filter is orthogonal to source_id/kind
    assert store.list_posts(source_id=SRC, published_only=True)[0].id == 1
    assert store.list_posts(source_id=123, published_only=True) == []


def test_queue_list_accepts_a_comma_separated_status_list(db):
    q = Queue(db.conn)
    q.enqueue(SRC, 1, media_type="video")
    q.enqueue(SRC, 2, media_type="video")
    q.enqueue(SRC, 3, media_type="video")
    t1 = q.claim(limit=1)[0]
    q.fail(int(t1["id"]), error="x", permanent=True)   # dead_letter
    t2 = q.claim(limit=1)[0]
    q.fail(int(t2["id"]), error="x")                   # retry_wait
    q.enqueue(SRC, 4, media_type="video")
    rows = q.list(status="dead_letter,retry_wait", limit=50)
    got = sorted(r["tg_msg_id"] for r in rows)
    assert got == [1, 2]
    # a single status still works exactly as before
    assert [r["tg_msg_id"] for r in q.list(status="pending", limit=50)] == [4, 3]


# -- 3. frame-with-video album send -------------------------------------------

class _AlbumSink:
    def __init__(self):
        self.files = []
        self.albums = []

    async def send_file(self, chat, media, *, caption, reply_to):
        self.files.append(media)
        return _A(id=11)

    async def send_album(self, chat, media, *, caption, reply_to):
        self.albums.append(list(media))
        return [_A(id=21), _A(id=22)]


class _FrameClient:
    pass


def _msg(msg_id=500):
    return _A(id=msg_id, chat_id=SRC, date=datetime(2026, 5, 12, 10, 30),
              text="hello", media="MEDIA", grouped_id=None,
              file=_A(id="FILE1"), video=_A(duration=60, size=1000, w=1920, h=1080))


def _proc(db, sink, tmp_path, frame_dir=True):
    from app.core.posts import PostStore
    return VideoProcessor(
        resolver=RuleResolver(db.conn), is_sent=db.is_sent,
        mark_sent=db.mark_sent, events=EventLog(db.conn), target_chat=-100777,
        category_of=lambda sid: None, category_topic=lambda cid: None,
        category_name=lambda cid: "", source_info=lambda sid: ("Chan", None),
        sink=sink, post_store=PostStore(db.conn),
        frame_dir=str(tmp_path / "frames") if frame_dir else None)


def _patch_frame(monkeypatch, tmp_path, fail=False):
    """Make media_cache.get_or_download + frames.regenerate_frame fake."""
    from app.core import frames, media_cache
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 16)

    async def fake_download(client, file_id, cache_dir, **kw):
        return video

    class _Res:
        path = tmp_path / "frame.jpg"

    def fake_regen(video_path, *, out_dir, post_id, **kw):
        if fail:
            raise frames.FrameError("no ffmpeg")
        p = tmp_path / f"frame-{post_id}.jpg"
        p.write_bytes(b"jpeg")
        return _A(path=p, at_seconds=3.0)

    monkeypatch.setattr(media_cache, "get_or_download", fake_download)
    monkeypatch.setattr(frames, "regenerate_frame", fake_regen)
    (tmp_path / "frames").mkdir(exist_ok=True)


def _send_single(db, proc, task_msg_type="video"):
    q = Queue(db.conn)
    q.enqueue(SRC, 500, media_type=task_msg_type)
    task = dict(q.claim(limit=1)[0])

    async def run():
        return await proc._send_single(_FrameClient(), q, task, _msg(),
                                       SRC, None, None)
    return asyncio.run(run())


def test_single_video_is_sent_alone_frame_pairing_removed(db, tmp_path, monkeypatch):
    """3.27.20 (owner: «куча одиночных видео без подписи»): a grouped
    «frame + video» album hides the caption under its first element, so the
    video reads as «пост без текста». Single videos now ALWAYS ship as one
    captioned post; the frame stays a Mini-App artifact only."""
    _patch_frame(monkeypatch, tmp_path)
    sink = _AlbumSink()
    proc = _proc(db, sink, tmp_path)
    # the intake path always captures the post before enqueue — mirror that
    from app.core.posts import PostStore
    PostStore(db.conn).capture_single(
        source_id=SRC, origin_chat=SRC, origin_msg_id=500, message=_msg())
    status = _send_single(db, proc)
    assert status == "succeeded"
    # no album is ever created from our own frame generation
    assert sink.albums == []
    assert sink.files == ["MEDIA"]
    # the frame itself was still generated and persisted for the Mini App
    p = PostStore(db.conn).get_by_origin(SRC, 500)
    assert p is not None and p.frame_path


def test_frame_failure_keeps_plain_video_send(db, tmp_path, monkeypatch):
    _patch_frame(monkeypatch, tmp_path, fail=True)
    sink = _AlbumSink()
    proc = _proc(db, sink, tmp_path)
    status = _send_single(db, proc)
    assert status == "succeeded"
    assert sink.albums == []
    assert sink.files == ["MEDIA"]


def test_no_frame_dir_never_attempts_a_frame(db, tmp_path, monkeypatch):
    _patch_frame(monkeypatch, tmp_path)
    sink = _AlbumSink()
    proc = _proc(db, sink, tmp_path, frame_dir=False)
    status = _send_single(db, proc)
    assert status == "succeeded"
    assert sink.albums == []
    assert sink.files == ["MEDIA"]


def test_photo_task_is_never_upgraded_to_an_album(db, tmp_path, monkeypatch):
    _patch_frame(monkeypatch, tmp_path)
    sink = _AlbumSink()
    proc = _proc(db, sink, tmp_path)
    status = _send_single(db, proc, task_msg_type="photo")
    assert status == "succeeded"
    assert sink.albums == []
    assert sink.files == ["MEDIA"]


def test_generated_frame_is_persisted_on_the_canonical_post(db, tmp_path, monkeypatch):
    from app.core.posts import PostStore
    _patch_frame(monkeypatch, tmp_path)
    _insert_post(db.conn, post_id=9, msg_id=500)
    sink = _AlbumSink()
    proc = _proc(db, sink, tmp_path)
    _send_single(db, proc)
    p = PostStore(db.conn).get(9)
    assert p is not None
    assert p.frame_path and str(p.frame_path).endswith(".jpg")
    assert p.frame_source == "auto"