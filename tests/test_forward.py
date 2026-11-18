"""Tests for video detection and forwarding logic (no real Telegram)."""
from __future__ import annotations

import asyncio

import pytest

from app.core import forward


class _Attr:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def make_message(*, video=None, gif=None, video_note=None, doc=None,
                 duration=None, text="", media=None, grouped_id=None,
                 file=None):
    return _Attr(
        video=video, gif=gif, video_note=video_note, document=doc,
        text=text, media=media, grouped_id=grouped_id,
        file=_Attr(duration=duration) if file is not False else file,
    )


def make_event(chat_id, msg_id, message, *, outgoing=False, is_private=False):
    return _Attr(chat_id=chat_id, message=message, id=msg_id,
                 outgoing=outgoing, is_private=is_private)


def test_video_detected() -> None:
    msg = make_message(video=_Attr(), duration=120, media="m", file=_Attr(duration=120))
    assert forward.is_video_message(msg) is True


def test_gif_not_video() -> None:
    msg = make_message(gif=_Attr(), file=_Attr(duration=5))
    assert forward.is_video_message(msg) is False


def test_video_note_not_video() -> None:
    msg = make_message(video_note=_Attr(), file=_Attr(duration=5))
    assert forward.is_video_message(msg) is False


def test_plain_document_not_video() -> None:
    msg = make_message(doc=_Attr(), file=False)
    assert forward.is_video_message(msg) is False


def test_short_video_below_min_rejected() -> None:
    msg = make_message(video=_Attr(), duration=5, media="m", file=_Attr(duration=5))
    assert forward.passes_min_duration(msg, min_seconds=30) is False




def test_forward_marks_sent_only_after_success(db) -> None:
    calls = []

    class Sink:
        async def send_file(self, chat, media, *, caption, reply_to):
            calls.append(1)

    event = make_event(-1001, 99, make_message(video=_Attr(), duration=60,
                                               media="m", file=_Attr(duration=60)))
    route = {"topic_id": 10, "min_seconds": 30}

    async def run():
        await forward.forward_video_event(event, route, sink=Sink(),
                                          is_sent=db.is_sent, mark_sent=db.mark_sent)
    asyncio.run(run())
    assert calls == [1]
    assert db.is_sent(-1001, 99) is True


def test_forward_skips_already_sent(db) -> None:
    db.mark_sent(-1001, 5)
    event = make_event(-1001, 5, make_message(video=_Attr(), duration=60,
                                              media="m", file=_Attr(duration=60)))
    route = {"topic_id": 10, "min_seconds": 30}
    sent = []

    class Sink:
        async def send_file(self, *a, **k):
            sent.append(1)

    async def run():
        await forward.forward_video_event(event, route, sink=Sink(),
                                          is_sent=db.is_sent, mark_sent=db.mark_sent)
    asyncio.run(run())
    assert sent == []


def test_forward_ignores_outgoing() -> None:
    event = make_event(-1001, 2, make_message(video=_Attr(), duration=60,
                                              media="m", file=_Attr(duration=60)), outgoing=True)
    route = {"topic_id": 10, "min_seconds": 30}
    sent = []

    class Sink:
        async def send_file(self, *a, **k):
            sent.append(1)

    async def run():
        await forward.forward_video_event(event, route, sink=Sink(),
                                          is_sent=lambda c, m: False)
    asyncio.run(run())
    assert sent == []


def test_forward_ignores_private() -> None:
    event = make_event(-1001, 2, make_message(video=_Attr(), duration=60,
                                              media="m", file=_Attr(duration=60)), is_private=True)
    route = {"topic_id": 10, "min_seconds": 30}
    sent = []

    class Sink:
        async def send_file(self, *a, **k):
            sent.append(1)

    async def run():
        await forward.forward_video_event(event, route, sink=Sink(),
                                          is_sent=lambda c, m: False)
    asyncio.run(run())
    assert sent == []
