"""3.27.3 — album caption parity: EVERY delivered album message must carry
the owner's caption template.

Prod (31.12): fresh «frame + video» pair deliveries left the sibling with an
EMPTY caption — Telegram's SendMultiMediaRequest puts the group caption on
the first message only. The owner: «абсолютно во всех темах, за всё время —
МОЁ описание». The chat-truth sweep repaired history; this makes new
deliveries correct at the root.
"""
from __future__ import annotations

import asyncio

from app.core import processor as proc_mod
from app.core.queue import Queue


class _Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _msg():
    return _Msg(id=14995, text="orig caption", media=object(),
                video=None, photo=None, date=None, file=None,
                grouped_id=None)


class Resolver:
    def evaluate_message(self, msg, *, source_id, category_id):
        return True, ""

    def effective(self, source_id, category_id):
        from app.core.rules import RuleConfig
        return RuleConfig()


class Sink:
    def __init__(self, album_ids=(601, 602)):
        self.sent = []
        self.edits = []
        self._album_ids = album_ids

    async def send_file(self, *a, **k):
        self.sent.append(("file", a, k))
        return _Msg(id=555)

    async def send_album(self, *a, **k):
        self.sent.append(("album", a, k))
        return [_Msg(id=i) for i in self._album_ids]

    async def edit_caption(self, chat, msg_id, caption):
        self.edits.append((chat, msg_id, caption))


class NoFwd:
    """Not callable -> the fast-forward branch is skipped entirely."""

    async def get_messages(self, peer, ids):
        return _msg()


def _proc(db, sink):
    return proc_mod.VideoProcessor(
        resolver=Resolver(), is_sent=lambda *a, **k: False,
        mark_sent=lambda *a, **k: None, events=None,
        target_chat=-1004202424528, category_of=lambda s: 1,
        category_topic=lambda c: 7, category_name=lambda c: "C1",
        source_info=lambda s: ("Src", None), sink=sink, post_store=None,
        frame_dir=None)


def test_frame_video_pairing_removed_single_send(db, monkeypatch):
    """3.27.20 (owner: «куча одиночных видео без подписи»): even when a
    frame IS available, the video ships as ONE captioned post — the old
    «frame + video» album hid the caption under its first element."""
    async def _frame(self, client, msg, source_id):
        return "/tmp/frame.jpg"

    monkeypatch.setattr(proc_mod.VideoProcessor, "_video_frame_path",
                        _frame, raising=True)
    sink = Sink(album_ids=(601, 602))
    q = Queue(db.conn)
    q.enqueue(-1001759623953, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    p = _proc(db, sink)
    out = asyncio.run(p.process(NoFwd(), q, task))
    assert out == "succeeded"
    assert sink.sent and sink.sent[0][0] == "file"
    # the caption went WITH the send — no follow-up edits, no grouped pair
    assert sink.edits == []


def test_single_file_upload_needs_no_extra_caption_edits(db, monkeypatch):
    # no frame available -> plain single send_file; the caption goes WITH
    # the send, so no follow-up edit_message must fire
    async def _noframe(self, client, msg, source_id):
        return None

    monkeypatch.setattr(proc_mod.VideoProcessor, "_video_frame_path",
                        _noframe, raising=True)
    sink = Sink()
    q = Queue(db.conn)
    q.enqueue(-1001759623953, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    p = _proc(db, sink)
    out = asyncio.run(p.process(NoFwd(), q, task))
    assert out == "succeeded"
    assert sink.sent and sink.sent[0][0] == "file"
    assert sink.edits == []


def test_send_album_helper_edits_every_sibling(db):
    sink = Sink(album_ids=(701, 702, 703))
    q = Queue(db.conn)
    q.enqueue(-1001759623953, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    p = _proc(db, sink)
    album = [_Msg(id=1, media=object(), text="a", date=None),
             _Msg(id=2, media=object(), text="b", date=None),
             _Msg(id=3, media=object(), text="c", date=None)]
    out = asyncio.run(p._send_album(NoFwd(), q, task, album[0], album,
                                    -1001759623953, 1, None))
    assert out == "succeeded"
    edited_ids = sorted(mid for _, mid, _ in sink.edits)
    assert edited_ids == [701, 702, 703]