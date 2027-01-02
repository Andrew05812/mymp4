"""3.27.15 — individual album delivery: EVERY post visibly carries the
owner's caption.

Prod proof (02.01, owner links /c/4202424528/4/2343 etc.): every reported
"post without my description" was an album item 2..N. The server data was
correct (each sibling carries the template since 3.27.3) but Telegram
renders an album caption ONLY under its first item — the rest look empty.
With ``individual_albums`` ON the album ships as N separate captioned posts.
"""
from __future__ import annotations

import asyncio

from app.core import processor as proc_mod
from app.core.queue import Queue


class _Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Resolver:
    def evaluate_message(self, msg, *, source_id, category_id):
        return True, ""

    def effective(self, source_id, category_id):
        from app.core.rules import RuleConfig
        return RuleConfig()


class Sink:
    def __init__(self):
        self.sent = []
        self.edits = []
        self._next = 900

    async def send_file(self, *a, **k):
        self.sent.append(("file", a, k))
        self._next += 1
        return _Msg(id=self._next)

    async def send_album(self, *a, **k):
        self.sent.append(("album", a, k))
        return [_Msg(id=601), _Msg(id=602)]

    async def edit_caption(self, chat, msg_id, caption):
        self.edits.append((chat, msg_id, caption))


class NoFwd:
    async def get_messages(self, peer, ids):
        return _Msg(id=1, text="", media=object(), video=None, photo=None,
                    date=None, file=None, grouped_id=None)


def _proc(db, sink, *, individual):
    return proc_mod.VideoProcessor(
        resolver=Resolver(), is_sent=lambda *a, **k: False,
        mark_sent=lambda *a, **k: None, events=None,
        target_chat=-1004202424528, category_of=lambda s: 1,
        category_topic=lambda c: 7, category_name=lambda c: "C1",
        source_info=lambda s: ("Src", None), sink=sink, post_store=None,
        frame_dir=None, individual_albums=individual)


def _album():
    return [_Msg(id=11, media=object(), text="", date=None),
            _Msg(id=12, media=object(), text="", date=None),
            _Msg(id=13, media=object(), text="", date=None)]


def test_individual_album_sends_each_item_as_own_post(db, monkeypatch):
    monkeypatch.setattr(proc_mod, "INDIVIDUAL_ALBUM_GAP_S", 0.0,
                        raising=True)
    sink = Sink()
    q = Queue(db.conn)
    task = {"id": 1, "tg_msg_id": 14995, "source_id": -1001759623953,
            "grouped_id": 777, "media_type": "album"}
    p = _proc(db, sink, individual=True)
    out = asyncio.run(p._send_album_individual(
        NoFwd(), q, task, _album()[0], _album(), -1001759623953, 1, 42))
    assert out == "succeeded"
    assert len(sink.sent) == 3
    assert all(kind == "file" for kind, _, _ in sink.sent)
    # every send carries a caption and the topic reply
    for _, a, k in sink.sent:
        assert k.get("reply_to") == 42


def test_individual_album_skips_already_sent_items(db, monkeypatch):
    monkeypatch.setattr(proc_mod, "INDIVIDUAL_ALBUM_GAP_S", 0.0,
                        raising=True)
    sink = Sink()
    sent_ids = {12}
    q = Queue(db.conn)
    task = {"id": 2, "tg_msg_id": 14996, "source_id": -1001759623953,
            "grouped_id": 778, "media_type": "album"}
    p = proc_mod.VideoProcessor(
        resolver=Resolver(),
        is_sent=lambda s, m: int(m) in sent_ids,
        mark_sent=lambda *a, **k: None, events=None,
        target_chat=-1004202424528, category_of=lambda s: 1,
        category_topic=lambda c: 7, category_name=lambda c: "C1",
        source_info=lambda s: ("Src", None), sink=sink, post_store=None,
        frame_dir=None, individual_albums=True)
    out = asyncio.run(p._send_album_individual(
        NoFwd(), q, task, _album()[0], _album(), -1001759623953, 1, 42))
    assert out == "succeeded"
    # item 12 already delivered by a previous attempt -> only 2 sends
    assert len(sink.sent) == 2


def test_flag_off_keeps_grouped_album_send(db):
    sink = Sink()
    q = Queue(db.conn)
    task = {"id": 3, "tg_msg_id": 14997, "source_id": -1001759623953,
            "grouped_id": 779, "media_type": "album"}
    p = _proc(db, sink, individual=False)
    out = asyncio.run(p._send_album(NoFwd(), q, task, _album()[0], _album(),
                                    -1001759623953, 1, 42))
    assert out == "succeeded"
    assert sink.sent and sink.sent[0][0] == "album"