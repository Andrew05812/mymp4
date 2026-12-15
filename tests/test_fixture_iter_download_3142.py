"""3.14.2 P1 — FakeClient.iter_download must yield SEQUENTIAL chunks.

Defect reproduced & fixed in tests/e2e/fixture_app.py::FakeClient.iter_download:
the fake returned a CUMULATIVE prefix on every step
(`payload[offset : offset + (i+1)*chunk]`), so a multi-chunk consumer saw
"growing" data instead of real chunk boundaries. Any generator bug that
double-counted or mis-sliced chunks could hide behind this model.

Telethon semantics being mirrored (VERIFIED against the installed Telethon —
app/core/media_stream.py::_open_iter calls the fixture with limit=ceil(total/
MAX_CHUNK), i.e. Telethon's _iter_download/RequestIter convention "limit is
the total amount of items the iterator should return" = a CHUNK COUNT):
  * `offset`     — absolute start position within the file (bytes);
  * `limit`      — maximum number of CHUNKS to yield (None = to EOF);
  * `chunk_size` — bytes per yielded chunk;
  * chunks are sequential: chunk i covers [offset + i*chunk, offset + (i+1)*chunk);
  * the final chunk is trimmed to EOF (the consumer additionally truncates to
    the requested Range, exactly as with real Telethon);
  * closing the iterator stops it (production uses it on client disconnect).

Every test below asserts EXACT byte equality of the collected response with
the expected payload slice — length-only checks are not enough.
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

# Load fixture_app without executing its server bootstrap
_SPEC = importlib.util.spec_from_file_location(
    "fixture_app_3142", Path(__file__).resolve().parent / "e2e" / "fixture_app.py")
_fa = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_fa)


class _FakeMsg:
    def __init__(self, size):
        class M:
            pass
        self.media = M()
        self.media.size = size


def _client(payload: bytes):
    c = _fa.FakeClient.__new__(_fa.FakeClient)
    c._video_bytes = payload
    c._doc_bytes = None
    return c


async def _collect(it):
    out = []
    async for ch in it:
        out.append(ch)
    return out


def _mk(payload: bytes, **kw):
    c = _client(payload)
    return c, c.iter_download(_FakeMsg(len(payload)), **kw)


# ------------------------------------------------------------ required checks
def test_full_two_chunks_exact():
    async def _run():
        payload = bytes(range(256)) * 8          # 2048 bytes
        c, it = _mk(payload, chunk_size=1024)
        chunks = await _collect(it)
        assert len(chunks) == 2
        assert b"".join(chunks) == payload       # exact reconstruction
        assert chunks[0] == payload[0:1024]
        assert chunks[1] == payload[1024:2048]

    asyncio.run(_run())


def test_full_three_chunks_exact():
    async def _run():
        payload = bytes((i * 7) % 256 for i in range(3000))
        c, it = _mk(payload, chunk_size=1024)
        chunks = await _collect(it)
        assert len(chunks) == 3
        assert chunks == [payload[0:1024], payload[1024:2048], payload[2048:3000]]
        assert b"".join(chunks) == payload

    asyncio.run(_run())


def test_range_starting_inside_a_chunk():
    async def _run():
        payload = bytes((i * 13) % 251 for i in range(5000))
        # offset 1500 lands INSIDE chunk index 1 (chunk_size 1024); limit=2
        # chunks -> bytes [1500, 3548)
        c, it = _mk(payload, offset=1500, limit=2, chunk_size=1024)
        chunks = await _collect(it)
        expected = payload[1500:1500 + 2048]
        assert b"".join(chunks) == expected      # exact slice equality
        assert chunks[0] == payload[1500:2524]
        assert chunks[1] == payload[2524:3548]
        assert chunks[0][0] == payload[1500]     # starts at the offset

    asyncio.run(_run())


def test_range_ending_inside_last_chunk():
    async def _run():
        # the CONSUMER truncates the overrun; the fake trims to EOF only.
        # limit=3 chunks from 100 -> bytes [100, 1636); consumer would take
        # 100..1333 — emulate the consumer truncation here:
        payload = bytes((i * 29) % 256 for i in range(4096))
        c, it = _mk(payload, offset=100, limit=3, chunk_size=512)
        chunks = await _collect(it)
        assert b"".join(chunks) == payload[100:1636]
        assert len(chunks[-1]) == 1636 - 1124    # EOF-untouched third chunk
        # consumer-side truncation (what telegram_range_stream does):
        consumed = b"".join(chunks)[:1234]
        assert consumed == payload[100:1334]     # exact requested slice

    asyncio.run(_run())


def test_sequential_independent_ranges():
    async def _run():
        payload = bytes((i * 31) % 256 for i in range(8192))
        expected_slices = []
        for off, nchunks in ((0, 2), (4096, 1), (8000, 1), (2048, 6)):
            c, it = _mk(payload, offset=off, limit=nchunks, chunk_size=512)
            chunks = await _collect(it)
            exp = payload[off:off + nchunks * 512]
            assert b"".join(chunks) == exp
            expected_slices.append(exp)
        # every download modelled the file independently (offset honoured each time)
        assert all(s[0] == p[0] for s, p in zip(expected_slices,
                   (payload[0:1], payload[4096:4097], payload[8000:8001],
                    payload[2048:2049])))

    asyncio.run(_run())


def test_empty_download():
    async def _run():
        payload = b""
        c, it = _mk(payload, offset=0, limit=2, chunk_size=512)
        chunks = await _collect(it)
        assert chunks == []

    asyncio.run(_run())


def test_offset_beyond_eof():
    async def _run():
        payload = b"abcde"
        c, it = _mk(payload, offset=99, limit=2)
        assert await _collect(it) == []

    asyncio.run(_run())


def test_iterator_break_then_close():
    async def _run():
        payload = bytes(range(256)) * 4           # 1024
        c, it = _mk(payload, chunk_size=256)
        got = []
        async for ch in it:
            got.append(ch)
            if len(got) == 1:
                break                              # consumer stops after chunk 1
        assert got == [payload[0:256]]
        it.close()
        # further iteration after close yields nothing (no resurrection)
        assert await _collect(it) == []
        assert getattr(c, "_stream_closed", 0) == 1

    asyncio.run(_run())


def test_close_after_first_chunk_stops_stream():
    async def _run():
        payload = bytes((i * 3) % 256 for i in range(4096))
        c, it = _mk(payload, chunk_size=512)
        first = None
        async for ch in it:
            first = ch
            it.close()
            break
        assert first == payload[0:512]
        assert await _collect(it) == []
        assert c._stream_closed == 1

    asyncio.run(_run())


def test_limit_one_chunk():
    async def _run():
        payload = b"0123456789"
        c, it = _mk(payload, offset=2, limit=1, chunk_size=3)
        chunks = await _collect(it)
        assert chunks == [b"234"]        # exactly one chunk, exact bytes
        assert b"".join(chunks) == payload[2:5]

    asyncio.run(_run())


def test_no_cumulative_prefix_regression():
    """The exact 3.14.1-defect signature: chunk i must NOT contain the bytes
    of chunk 0..i-1. With the old fake, chunk[1] started at `offset` again."""
    async def _run():
        # non-repeating content: each chunk is byte-distinct
        payload = bytes(((i * 7 + i // 251) % 256) for i in range(2048))
        c, it = _mk(payload, offset=256, chunk_size=256)
        chunks = await _collect(it)
        assert len(chunks) >= 2
        assert chunks[0] == payload[256:512]
        assert chunks[1] == payload[512:768]   # second chunk: AFTER the first
        assert chunks[0] != chunks[1]          # old fake repeated the prefix

    asyncio.run(_run())