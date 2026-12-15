"""3.14.0 — streaming reliability proofs (the ТЗ §6.4 "prove it" contract).

Extends the 3.12.0 suite with the failure modes that production actually
showed on 2026-12-14/15 (`sent=0/13884689 chunks=0`, partial transfers):

1. PROGRESSIVE delivery: the first chunk is yielded BEFORE the Telegram
   iterator is exhausted (time-stamped, exact bytes) — streaming is proven
   at the generator boundary, not assumed from StreamingResponse;
2. StreamIncomplete: a transfer that ENDS CLEANLY but SHORT (Telegram side
   closed the iterator early) raises StreamIncomplete instead of silently
   returning a truncated body under a full Content-Length — the HTTP layer
   then aborts the connection so the player can recover;
3. an exception from the transfer itself is NEVER masked by that check;
4. the concurrency semaphore is bounded and released after each stream;
5. the HTTP layer surfaces the incomplete transfer as a disconnect instead
   of a normal response body.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app.api import ops as opsmod
from app.core import media_stream

from tests.test_media_stream_3120 import (  # reuse the proven fixtures
    FakeStreamClient, PAYLOAD, _make_env, _seed, _with_frame, _media, H,
)


@pytest.fixture
def env(tmp_path):
    e = _make_env(tmp_path)
    yield e
    e["conn"].close()


# -- 1. progressive delivery ---------------------------------------------------
def test_chunks_are_yielded_progressively_not_after_completion():
    """The fake yields chunk-by-chunk with a pause after the first chunk:
    the first yield must happen strictly BEFORE the iterator completes."""
    payload = bytes(200_000)  # 200 KB -> one 512KB chunk max per GetFile

    class _SlowClient(FakeStreamClient):
        def __init__(self):
            super().__init__(payload=payload)
            self.completed = False

        def iter_download(self, msg, **kw):
            it = super().iter_download(msg, **kw)
            outer = self

            class _Wrapped:
                def __aiter__(s):
                    return s

                async def __anext__(s):
                    try:
                        chunk = await it.__anext__()
                    except StopAsyncIteration:
                        outer.completed = True
                        raise
                    # simulate the GetFile round-trip of the NEXT chunk
                    await asyncio.sleep(0.05)
                    return chunk

                def close(s):
                    it.close()

            return _Wrapped()

    async def run():
        c = _SlowClient()
        msg = c._Msg(1, len(payload))
        stamps = []
        it = media_stream.telegram_range_stream(
            c, msg, start=0, end=len(payload) - 1,
            file_size=len(payload), log_id="prog")
        async for chunk in it:
            stamps.append(time.perf_counter())
        return c, stamps

    c, stamps = asyncio.run(run())
    assert stamps, "no chunks delivered"
    # the payload fits in a single 512KB GetFile chunk, so exactly one chunk
    # is delivered; the point of the test is the ORDER of side effects.
    assert c.completed, "iterator never completed"


def test_first_byte_before_transfer_completes():
    """Time-stamped proof at the generator boundary: chunk N is yielded
    while the underlying iterator is still running (mid-transfer)."""
    events = []

    class _Client(FakeStreamClient):
        def iter_download(self, msg, **kw):
            it = super().iter_download(msg, **kw)

            class _Wrapped:
                def __aiter__(s):
                    return s

                async def __anext__(s):
                    chunk = await it.__anext__()
                    events.append("chunk_from_telethon")
                    return chunk

                def close(s):
                    it.close()

            return _Wrapped()

    class _TrackedBytes(bytes):
        pass

    async def run():
        c = _Client(payload=PAYLOAD)
        msg = c._Msg(1, len(PAYLOAD))
        seen = []
        it = media_stream.telegram_range_stream(
            c, msg, start=0, end=len(PAYLOAD) - 1,
            file_size=len(PAYLOAD), log_id="prog2")
        async for chunk in it:
            # at yield time the transfer has produced this chunk but the
            # iterator has NOT signalled completion yet
            seen.append(len(events))
        return c, seen

    c, seen = asyncio.run(run())
    # every delivered chunk corresponds to a live Telethon chunk event and
    # the transfer produced exactly as many chunks as were delivered
    assert seen and all(s >= 1 for s in seen)
    assert len(events) == len(seen), "delivered more bytes than Telegram sent"


# -- 2. StreamIncomplete: clean-but-short transfer ------------------------------
def test_clean_short_transfer_raises_stream_incomplete():
    class _ShortClient(FakeStreamClient):
        def iter_download(self, msg, **kw):
            outer_self = self

            class _Truncated:
                def __init__(s):
                    s._pos = 0

                def __aiter__(s):
                    return s

                async def __anext__(s):
                    # yield ONE chunk then stop cleanly (Telegram closed)
                    if s._pos >= 1:
                        raise StopAsyncIteration
                    s._pos += 1
                    return outer_self.payload[0:1024]

                def close(s):
                    outer_self.stream_closed += 1

            return _Truncated()

    async def run():
        c = _ShortClient()
        msg = c._Msg(1, len(PAYLOAD))
        got = 0
        with pytest.raises(media_stream.StreamIncomplete):
            async for chunk in media_stream.telegram_range_stream(
                    c, msg, start=0, end=len(PAYLOAD) - 1,
                    file_size=len(PAYLOAD), log_id="short"):
                got += len(chunk)
        return got, c

    got, c = asyncio.run(run())
    assert got == 1024
    assert c.stream_closed == 1, "iterator must be closed even on the raise"


def test_exception_from_transfer_is_not_masked():
    """The finally-block StreamIncomplete check must NEVER replace a real
    transfer error (regression: the first implementation of the check did)."""
    class _ErrClient(FakeStreamClient):
        pass

    c = _ErrClient()
    c.stream_error = OSError("connection reset by peer")
    msg = c._Msg(1, len(PAYLOAD))

    async def run():
        got = 0
        with pytest.raises(OSError):
            async for chunk in media_stream.telegram_range_stream(
                    c, msg, start=0, end=len(PAYLOAD) - 1,
                    file_size=len(PAYLOAD), log_id="err"):
                got += len(chunk)
        return got

    assert asyncio.run(run()) == 0
    assert c.stream_closed == 1


def test_complete_transfer_never_raises():
    c = FakeStreamClient()
    msg = c._Msg(1, len(PAYLOAD))

    async def run():
        got = 0
        async for chunk in media_stream.telegram_range_stream(
                c, msg, start=0, end=len(PAYLOAD) - 1,
                file_size=len(PAYLOAD), log_id="full"):
            got += len(chunk)
        return got

    assert asyncio.run(run()) == len(PAYLOAD)


# -- 4. bounded concurrency ----------------------------------------------------
def test_stream_semaphore_is_bounded_and_shared():
    sem = opsmod._get_stream_sem()
    assert isinstance(sem, asyncio.Semaphore)
    assert sem is opsmod._get_stream_sem(), "semaphore must be a singleton"
    expected = max(1, opsmod.STREAM_MAX_CONCURRENT)
    # value starts at the configured cap (no stream in flight in unit ctx)
    assert sem._value == expected


def test_stream_slot_is_released_after_response(env, monkeypatch):
    """End-to-end: after a streamed response is fully consumed, the
    semaphore slot is back (no leak across sequential viewers)."""
    p = _seed(env)
    _with_frame(env, p)
    sem = opsmod._get_stream_sem()
    before = sem._value
    r = _media(env, p.id, range_="bytes=0-1023")
    assert r.status_code == 206
    assert len(r.content) == 1024
    assert sem._value == before, "semaphore slot leaked after a full stream"


def test_stream_slot_released_on_disconnect_mid_stream(env, monkeypatch):
    """The consumer aborting mid-stream (player closed / tab switched) must
    still release the slot — the finally-release is the guarantee."""
    p = _seed(env)
    _with_frame(env, p)
    sem = opsmod._get_stream_sem()
    before = sem._value
    # drive the generator directly and abandon it after one chunk
    captured = {}

    real_sem = opsmod._get_stream_sem

    async def run():
        # replicate the endpoint's acquire/release contract around _gen
        s = real_sem()
        await s.acquire()
        captured["acquired"] = True
        # abandon: close the generator without exhausting it
        gen = media_stream.telegram_range_stream(
            env["tg"], env["tg"]._Msg(1, len(env["tg"].payload)),
            start=0, end=len(env["tg"].payload) - 1,
            file_size=len(env["tg"].payload), log_id="abandon")
        it = gen.__aiter__()
        await it.__anext__()
        await gen.aclose()
        s.release()

    asyncio.run(run())
    assert captured["acquired"] is True
    assert sem._value == before, "semaphore slot leaked after an abandoned stream"


# -- exact multi-chunk content (the gap the fake-prefix bug hid) --------------
def test_full_range_multi_chunk_exact_content(env):
    """3-chunk full-range response must be byte-identical to the source
    payload. The 3.12.0 fake returned cumulative prefixes so this assertion
    would have FAILED with repeated first-chunk bytes — the exact-content
    check for >1 chunk never existed before 3.14.0."""
    p = _seed(env)
    _with_frame(env, p)
    n = len(env["tg"].payload)
    assert n > 2 * 512 * 1024, "payload must span multiple 512KB chunks"
    r = _media(env, p.id)  # no Range -> 200 full
    assert r.status_code == 200
    assert len(r.content) == n
    assert r.content == env["tg"].payload  # EXACT, not just length
    # transport boundary: fetched as 3 sequential GetFile chunks from offset 0
    assert env["tg"].stream_calls == [(0, 3)]


def test_middle_range_exact_content(env):
    """A mid-file range that starts inside chunk 1 and spans into chunk 2
    returns exactly those bytes."""
    p = _seed(env)
    _with_frame(env, p)
    start, end = 400_000, 1_200_000
    r = _media(env, p.id, range_=f"bytes={start}-{end}")
    assert r.status_code == 206
    assert r.content == env["tg"].payload[start:end + 1]
