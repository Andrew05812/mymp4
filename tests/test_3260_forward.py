"""3.26.0 — instant delivery via Telegram server-side forward.

Owner: «там же не нужно ничего скачивать, чисто переслать изменённое и всё».
The historical path downloaded the full video over MTProxy and re-uploaded
it (10-50 min per clip at ~200 KB/s -> the «в работе» backlog). A native
forward is an instant server-side copy; the caption template is then
applied with one ``edit_message``. Forum destinations go through the
low-level ForwardMessagesRequest (top_msg_id routing).
"""
from __future__ import annotations

import asyncio

from telethon.errors import FloodWaitError

from app.core import processor as proc_mod
from app.core.queue import Queue, STATUS_SUCCEEDED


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
    def __init__(self):
        self.sent = []
        self.edits = []

    async def send_file(self, *a, **k):
        self.sent.append(("file", a, k))
        return _Msg(id=555)

    async def send_album(self, *a, **k):
        self.sent.append(("album", a, k))
        return _Msg(id=555)

    async def edit_caption(self, chat, msg_id, caption):
        self.edits.append((chat, msg_id, caption))


class Client:
    """Callable fake client: __call__ = the low-level request path (what
    Telethon's TelegramClient is); forward_messages = high-level path."""

    def __init__(self, msg, forward=None):
        self._msg = msg
        self.requests = []
        self._forward = forward

    async def __call__(self, request):
        self.requests.append(request)
        if self._forward is None:
            raise RuntimeError("no forward behaviour configured")
        return await self._forward(request)

    async def get_messages(self, peer, ids):
        return self._msg


def _proc(db, sink):
    return proc_mod.VideoProcessor(
        resolver=Resolver(), is_sent=lambda *a, **k: False,
        mark_sent=lambda *a, **k: None, events=None,
        target_chat=-1004202424528, category_of=lambda s: 1,
        category_topic=lambda c: 7, category_name=lambda c: "C1",
        source_info=lambda s: ("Src", None), sink=sink, post_store=None,
        frame_dir=None)


def _go(db, client, sink):
    q = Queue(db.conn)
    q.enqueue(-1001759623953, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    p = _proc(db, sink)
    out = asyncio.run(p.process(client, q, task))
    row = db.conn.execute(
        "SELECT status, delivered_msg_id FROM queue "
        "ORDER BY id DESC LIMIT 1").fetchone()
    return out, row


def test_forward_success_is_instant_and_edits_caption(db):
    sink = Sink()

    async def fwd(request):
        # the LOW-LEVEL request must route into the forum topic
        assert int(getattr(request, "top_msg_id", 0) or 0) == 7
        assert list(getattr(request, "id", [])) == [14995]
        return [_Msg(id=777)]

    out, row = _go(db, Client(_msg(), forward=fwd), sink)
    assert out == "succeeded"
    assert row["status"] == STATUS_SUCCEEDED
    assert row["delivered_msg_id"] == 777
    # caption template applied via edit on the forwarded copy
    assert len(sink.edits) == 1
    assert sink.edits[0][1] == 777
    # and NOTHING was uploaded
    assert sink.sent == []


def test_forward_missing_falls_back_to_upload(db):
    sink = Sink()
    # a client with no callable behaviour -> forward path skipped entirely

    class NoFwd:
        async def get_messages(self, peer, ids):
            return _msg()

    q = Queue(db.conn)
    q.enqueue(-1001759623953, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    p = _proc(db, sink)
    out = asyncio.run(p.process(NoFwd(), q, task))
    assert out == "succeeded"
    assert sink.sent and sink.sent[0][0] == "file"
    assert sink.edits == []


def test_forward_transient_error_falls_back(db):
    sink = Sink()

    async def fwd(request):
        raise RuntimeError("rpc 400: no forward here")

    out, row = _go(db, Client(_msg(), forward=fwd), sink)
    assert out == "succeeded"
    assert sink.sent and sink.edits == []


def test_forward_floodwait_is_retry(db):
    exc = FloodWaitError.__new__(FloodWaitError)
    exc.code = 420
    exc.request = None
    exc.message = "FloodWait: 30"
    exc.seconds = 30

    async def fwd(request):
        raise exc

    sink = Sink()
    q = Queue(db.conn)
    q.enqueue(-1001759623953, 14995, media_type="video")
    task = q.claim(limit=1)[0]
    p = _proc(db, sink)
    out = asyncio.run(p.process(Client(_msg(), forward=fwd), q, task))
    assert out == "retry_wait"


def test_flag_off_uses_upload_path(db, monkeypatch):
    monkeypatch.setattr(proc_mod, "_FAST_FORWARD", False)
    sink = Sink()

    async def fwd(request):
        raise AssertionError("must not be called when the flag is off")

    out, row = _go(db, Client(_msg(), forward=fwd), sink)
    assert out == "succeeded"
    assert sink.sent and sink.edits == []

def test_forward_updates_shape_extracts_message(db):
    """3.26.1 (prod: dest_msg=None on every low-level forward): the raw
    messages.forwardedMessages result carries the copies inside `updates` —
    the extraction must find them so the caption edit has its target."""
    from telethon.tl import types as tt
    sink = Sink()
    inner = tt.Message(id=888, peer_id=tt.PeerChannel(channel_id=-1004202424528))

    class _U:
        message = inner

    class _Res:
        updates = [_U()]

    async def fwd(request):
        return _Res()

    out, row = _go(db, Client(_msg(), forward=fwd), sink)
    assert out == "succeeded"
    assert row["delivered_msg_id"] == 888
    assert len(sink.edits) == 1 and sink.edits[0][1] == 888
