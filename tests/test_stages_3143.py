"""3.14.3 (task 3) — precise TTFB stage semantics.

The 3.14.2 timeline conflated three distinct events (iterator creation,
Telethon first chunk, HTTP first byte). These tests pin the 3.14.3 model,
verified against the INSTALLED Telethon 1.45.0 behaviour:

    route_entry -> auth_done -> resolve_done -> sem_acquired
        -> iter_created            (_open_iter returned; NO network I/O)
        -> first_await_start       (first __anext__ begins == GetFile RPC)
        -> first_telegram_chunk    (first __anext__ returned)
        -> first_yield             (generator handed chunk to consumer)
        -> asgi_send               (first non-empty body via real ASGI send)

Covers the mandatory checklist: order, monotonicity, no negatives, the
first-await wait measurement, iter_created vs first_await_start, first_chunk
vs first_yield, real ASGI send measurement, no secrets in logs, Telethon
exception before the first chunk, client disconnect (close called), no
breaking route changes, backwards compatibility of the stage kwargs.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

import pytest

from app.api import ops as opsmod
from app.core import media_stream

from tests.test_media_stream_3120 import FakeStreamClient

STAGES_3143 = ["iter_created", "first_await_start", "first_telegram_chunk",
               "first_yield"]


def _run(coro):
    return asyncio.run(coro)


def _collect(gen):
    async def _r():
        out = []
        async for c in gen:
            out.append(c)
        return out
    return _run(_r())


# --------------------------------------------------------------------------
# 1-4: order / monotonicity / no negatives / first-await wait measurement
# --------------------------------------------------------------------------
def test_stage_order_monotonic_and_measures_first_await():
    # A client whose FIRST chunk arrives only after ~120 ms -- exactly the
    # Telethon GetFile round-trip we must isolate (verified: Telethon 1.45
    # performs the RPC inside the first __anext__, not at iterator creation).
    payload = bytes(range(256)) * 900  # < one 512 KB chunk
    slow = FakeStreamClient(payload=payload)
    real_iter = slow.iter_download

    def patched_iter(*a, **k):
        it = real_iter(*a, **k)

        class Delayed:
            def __init__(self):
                self._it = it
                self.first = True

            def __aiter__(self):
                return self

            async def __anext__(self):
                if self.first:
                    self.first = False
                    await asyncio.sleep(0.12)  # simulated GetFile latency
                return await self._it.__anext__()

            def close(self):
                c = getattr(self._it, "close", None)
                if c:
                    c()

        return Delayed()

    slow.iter_download = patched_iter
    stages: dict = {"route_entry": 0.0}
    t_route = time.perf_counter()
    chunks = _collect(media_stream.telegram_range_stream(
        slow, slow._Msg(1, len(payload)), start=0, end=len(payload) - 1,
        file_size=len(payload), log_id="t", stages=stages, t_route=t_route))  # noqa: E501
    assert b"".join(chunks) == payload
    for k in STAGES_3143:
        assert k in stages, f"missing {k}"
        assert stages[k] >= 0.0
    assert (stages["iter_created"] <= stages["first_await_start"]
            <= stages["first_telegram_chunk"] <= stages["first_yield"])
    # 5: iter_created vs first_await_start are DIFFERENT events; creation
    # itself is immediate (no I/O), the gap here is only interpreter time.
    assert stages["first_await_start"] - stages["iter_created"] < 50.0
    # 4/6: the simulated 120 ms GetFile wait is attributable EXACTLY to the
    # first-await -> first-chunk interval ...
    wait = stages["first_telegram_chunk"] - stages["first_await_start"]
    assert 100.0 <= wait <= 400.0, wait
    # ... and is NOT mixed into iter_created..first_await_start.
    assert stages["first_yield"] - stages["first_telegram_chunk"] < 50.0


# --------------------------------------------------------------------------
# 9: Telethon exception BEFORE the first chunk
# --------------------------------------------------------------------------
def test_exception_before_first_chunk_keeps_partial_stages():
    # The fixture's own hook: stream_error is raised by the FIRST __anext__.
    client = FakeStreamClient(payload=b"x" * 100)
    client.stream_error = ConnectionError("telethon down before first chunk")
    stages: dict = {"route_entry": 0.0}
    t_route = time.perf_counter()
    with pytest.raises(ConnectionError):
        _collect(media_stream.telegram_range_stream(
            client, client._Msg(1, 100), start=0, end=99,
            file_size=100, log_id="t", stages=stages, t_route=t_route))
    assert "iter_created" in stages and "first_await_start" in stages
    assert "first_telegram_chunk" not in stages
    assert "first_yield" not in stages
    # iterator closed even on the exception path (no leaked transfer)
    assert client.stream_closed >= 1


# --------------------------------------------------------------------------
# 10: client disconnect -> consumer stops -> iterator closed, no leak
# --------------------------------------------------------------------------
def test_consumer_stop_closes_iterator():
    # 1 MB payload, 64 KB chunks -> several chunks; stop after the second.
    client = FakeStreamClient(payload=b"y" * 1_000_000)
    real_iter = client.iter_download

    def tracked(*a, **k):
        it = real_iter(*a, **k)

        class Tracked:
            def __init__(self):
                self._it = it

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self._it.__anext__()

            def close(self):
                client.stream_closed += 1

        return Tracked()

    client.iter_download = tracked

    async def _consume_two():
        n = 0
        async for _c in media_stream.telegram_range_stream(
                client, client._Msg(1, 1_000_000), start=0, end=999_999,
                file_size=1_000_000, log_id="t"):
            n += 1
            if n == 2:
                break  # player closed mid-stream
        return n

    # force small chunks so >2 chunks exist: patch MAX_CHUNK for the call
    import app.core.media_stream as ms
    old = ms.MAX_CHUNK
    ms.MAX_CHUNK = 64 * 1024
    try:
        assert _run(_consume_two()) == 2
    finally:
        ms.MAX_CHUNK = old
    assert client.stream_closed >= 1


# --------------------------------------------------------------------------
# 7: the real ASGI body send (TimedStreamingResponse)
# --------------------------------------------------------------------------
def test_timed_streaming_response_measures_asgi_send():
    from fastapi.responses import StreamingResponse

    async def body():
        yield b"chunk-1"
        yield b"chunk-2"

    stages: dict = {"route_entry": 0.0, "sem_acquired": 1.0}
    t_route = time.perf_counter()
    resp = opsmod.TimedStreamingResponse(
        body(), status_code=206,
        headers={"Content-Range": "bytes 0-13/999"},
        stages=stages, t_route=t_route, sem_ms=1.0, log_ctx="test")

    sent: list = []

    async def fake_send(message):
        if message.get("type") == "http.response.body" and message.get("body"):
            await asyncio.sleep(0.02)  # simulate slow client write
        sent.append(message)

    async def fake_receive():
        # never signals a disconnect while the body streams
        await asyncio.get_event_loop().create_future()

    _run(resp({"type": "http"}, fake_receive, fake_send))
    assert "asgi_send" in stages
    assert stages["route_entry"] <= stages["asgi_send"]
    # the body actually went out untouched (206 + both chunks)
    start = [m for m in sent if m.get("type") == "http.response.start"][0]
    assert start["status"] == 206
    body_msgs = [m for m in sent
                 if m.get("type") == "http.response.body" and m.get("body")]
    assert b"".join(m["body"] for m in body_msgs) == b"chunk-1chunk-2"


def test_timed_streaming_response_no_stages_is_transparent():
    # stages=None -> pure pass-through, response still works (contract).
    from fastapi.responses import StreamingResponse

    async def body():
        yield b"ok"

    sent: list = []

    async def fake_send(message):
        sent.append(message)

    async def fake_receive():
        return {"type": "http.disconnect"}

    resp = opsmod.TimedStreamingResponse(body(), status_code=200,
                                         stages=None)
    _run(resp({"type": "http"}, fake_receive, fake_send))
    assert any(m.get("body") == b"ok" for m in sent)


# --------------------------------------------------------------------------
# 8: no secrets can reach the log line
# --------------------------------------------------------------------------
def test_first_byte_log_line_has_no_secret_values(caplog):
    # The log line format is "media STREAM first byte <ctx> after Xms
    # stages=...". _fmt_stages already guarantees numeric-only values;
    # prove the FULL rendered line matches a strict numeric/known-word
    # pattern when the context carries only identifiers.
    stages = {"route_entry": 0.0, "auth_done": 1.0, "resolve_done": 2.0,
              "sem_acquired": 3.0, "iter_created": 3.1,
              "first_await_start": 3.2, "first_telegram_chunk": 900.0,
              "first_yield": 901.0, "asgi_send": 902.0}
    with caplog.at_level(logging.INFO, logger="app.api.ops"):
        opsmod.log.info("media STREAM first byte post=1 pos=2 size=3 "
                        "range=0-2 after %.0fms stages=%s",
                        stages["asgi_send"] - stages["sem_acquired"],
                        opsmod._fmt_stages(stages))
    line = caplog.records[-1].getMessage()
    assert "post=1 pos=2 size=3" in line
    assert re.fullmatch(
        r"media STREAM first byte post=\d+ pos=\d+ size=\d+ range=\d+-\d+ "
        r"after \d+ms stages=(?:[a-z_]+=[+-]?\d+)(?: [a-z_]+=[+-]?\d+)*",
        line), line


# --------------------------------------------------------------------------
# 11-12: no breaking changes; stage kwargs remain optional
# --------------------------------------------------------------------------
def test_stage_kwargs_optional_and_streaming_unchanged():
    payload = b"abcdefghij"
    client = FakeStreamClient(payload=payload)
    # no stages/t_route at all -> works exactly as before
    assert _collect(media_stream.telegram_range_stream(
        client, client._Msg(1, len(payload)), start=2, end=5,
        file_size=len(payload))) == [b"cdef"]
    # range within one chunk, exact bytes
    assert _collect(media_stream.telegram_range_stream(
        client, client._Msg(1, len(payload)), start=0, end=0,
        file_size=len(payload))) == [b"a"]