"""True HTTP Range streaming of ORIGINAL Telegram media (3.12.0).

The 3.11.x pipeline answered EVERY media request by first downloading the
COMPLETE file into the local media-cache (Telethon ``download_media``) and
only then serving bytes. In production a 6.29 MB cold-cache video took
**40.6 s to the first byte** (measured 2026-12-13) because the whole file had
to arrive from Telegram first; a 13.88 MB video would take ~90 s. A browser
only needs the first Range.

This module streams the requested byte range straight from Telegram through
Telethon's chunked file download (``iter_download`` / the private
``_iter_download`` which accepts ``msg_data`` for automatic
file-reference refresh -- the same machinery full downloads use):

* only the requested [start..end] slice is pulled (512 KB GetFile chunks);
* nothing is written to disk -- the bounded media-cache keeps its 3.11.0 role
  (photo thumbnails, frames) and full videos never land in it;
* the Telethon iterator is ALWAYS closed (``close()``) when the HTTP consumer
  stops, so a closed player / switched post aborts the Telegram transfer and
  returns the borrowed DC sender to the pool;
* per-request ``msg_data`` (chat, msg id) lets Telethon recover from a
  FileReference expiry mid-transfer without an extra get_messages round-trip
  where possible.
"""
from __future__ import annotations

import inspect
import logging
import time
from collections.abc import AsyncIterator

log = logging.getLogger("tg-video.media-stream")

MIN_CHUNK = 4096          # Telethon MIN_CHUNK_SIZE
MAX_CHUNK = 512 * 1024    # Telethon MAX_CHUNK_SIZE (one GetFile request)


class RangeNotSatisfiable(Exception):
    """The Range header is syntactically valid but cannot be satisfied
    (e.g. ``bytes=99-`` on a 100-byte file, ``bytes=5-4``) -> HTTP 416."""


class StreamIncomplete(Exception):
    """The Telegram transfer ENDED EARLY: fewer bytes arrived than the
    requested range promised (connection closed by the Telegram side,
    empty iterator, etc.).

    The HTTP response headers (206 + full Content-Length) are already out,
    so the only honest move is to RAISE — the server aborts the TCP
    connection, the browser fires a media network error and can resume with
    a fresh Range request. A silent early return would leave the player
    waiting for bytes that will never come (the 2026-12 "video freezes at
    N%" production symptom)."""


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Parse an HTTP ``Range`` header against a representation of ``size``
    bytes. Returns ``(start, end)`` INCLUSIVE, or ``None`` when the client
    asked for the whole file / sent nothing / sent a malformed header that
    per RFC 7233 the server MAY ignore (treated as "no range").

    Multi-range (``bytes=0-99,200-299``) is reduced to the FIRST range:
    media players send single ranges (2 MB seeks); returning the first keeps
    the response a plain ``206`` without multipart/byteranges complexity.
    """
    if size < 0:
        raise ValueError("size must be >= 0")
    if not header:
        return None
    h = header.strip()
    low = h.lower()
    if not low.startswith("bytes="):
        return None                      # wrong unit -> ignore (RFC 7233 3.1)
    spec = h.split("=", 1)[1].strip()
    if "," in spec:
        spec = spec.split(",", 1)[0].strip()
    if spec.count("-") != 1 or not spec:
        return None
    a, b = spec.split("-", 1)
    a, b = a.strip(), b.strip()
    try:
        if a == "":
            if b == "":
                return None
            suffix = int(b)
            if suffix < 0:
                return None
            if suffix == 0:
                raise RangeNotSatisfiable("zero-length suffix range")
            return (max(0, size - suffix), size - 1)
        start = int(a)
        if start < 0:
            return None
        if start >= size:
            raise RangeNotSatisfiable(
                f"first-byte-pos {start} beyond length {size}")
        if b == "":
            return (start, size - 1)
        end = int(b)
        if end < start:
            raise RangeNotSatisfiable(f"last-byte-pos {end} < first {start}")
        return (start, min(end, size - 1))
    except ValueError:
        return None                      # malformed numbers -> ignore


def _file_info(msg) -> tuple[int | None, int | None]:
    """``(dc_id, size)`` of the file behind ``msg`` (a Telethon Message or
    media object). Falls back to the message's stored size when the typed
    lookup is unavailable (fixture fakes). Both may be None."""
    try:
        from telethon import utils as tgu
        info = tgu._get_file_info(msg)
        return getattr(info, "dc_id", None), getattr(info, "size", None)
    except Exception:
        media = getattr(msg, "media", msg)
        size = getattr(media, "size", None)
        if size is None:
            size = getattr(getattr(media, "document", None), "size", None)
        try:
            size = int(size) if size else None
        except (TypeError, ValueError):
            size = None
        return None, size


def _msg_data(msg) -> tuple | None:
    """``(input_chat, message_id)`` for Telethon's file-reference refresh,
    when the message object carries them."""
    chat = getattr(msg, "input_chat", None)
    mid = getattr(msg, "id", None)
    if chat is not None and mid is not None:
        return (chat, mid)
    return None


async def _close(it) -> None:
    """Close a Telethon download iterator (async or sync close), silently."""
    try:
        c = getattr(it, "close", None)
        if c is None:
            return
        r = c()
        if inspect.isawaitable(r):
            await r
    except Exception:
        pass


def _open_iter(client, msg, *, start: int, end: int, file_size: int):
    """Open Telethon's chunked download iterator positioned at ``start`` and
    capped so it yields at most ``end - start + 1`` bytes.

    Prefers the private ``_iter_download`` with ``msg_data`` (same refresh
    path as ``download_media``); falls back to the public ``iter_download``
    for clients without it (fixtures, older Telethon)."""
    total = end - start + 1
    limit_chunks = max(1, (total + MAX_CHUNK - 1) // MAX_CHUNK)
    kwargs: dict = dict(offset=start, chunk_size=MAX_CHUNK,
                        request_size=MAX_CHUNK, limit=limit_chunks)
    dc, size = _file_info(msg)
    if size:
        kwargs["file_size"] = size
    if dc is not None:
        kwargs["dc_id"] = dc
    private = getattr(client, "_iter_download", None)
    if callable(private):
        md = _msg_data(msg)
        if md is not None:
            return private(msg, msg_data=md, **kwargs)
    public = getattr(client, "iter_download", None)
    if not callable(public):
        raise RuntimeError("client cannot stream Telegram files "
                           "(no iter_download)")
    return public(msg, **kwargs)


async def telegram_range_stream(client, msg, *, start: int, end: int,
                                file_size: int,
                                log_id: str = "",
                                stages: "dict | None" = None,
                                t_route: "float | None" = None,
                                ) -> AsyncIterator[bytes]:
    """Yield the bytes ``[start..end]`` (inclusive) of the Telegram file
    behind ``msg``, streaming chunk by chunk from Telegram.

    Guarantees:
    * exactly ``end - start + 1`` bytes are yielded (the final chunk is
      truncated if a 512 KB GetFile overran the range);
    * no more than ``ceil(total / 512K)`` GetFile chunks are requested;
    * the iterator is closed in a ``finally`` -- the Telegram transfer stops
      and the DC sender is released whenever the consumer stops (client
      disconnect, player closed, error);
    * the caller receives raw exceptions (network, FloodWait exhaustion)
      which the API layer logs and turns into a truncated response the
      browser can resume with a fresh Range request.
    """
    total = end - start + 1

    # 3.14.3 (task 3): precise stage timeline. All offsets are monotonic ms
    # from the HTTP handler entry (t_route); purely numeric, no secrets.
    # Semantics (verified against the INSTALLED Telethon 1.45.0):
    #   iter_created       -- _open_iter() returned the iterator object.
    #                         client._iter_download() performs NO network I/O;
    #                         creating it is NOT the start of GetFile.
    #   first_await_start  -- the first `__anext__()` call begins here. THIS
    #                         is when Telethon issues the first GetFile RPC.
    #   first_telegram_chunk -- that first `__anext__()` returned a chunk,
    #                         i.e. the first GetFile round-trip completed.
    #                         telegram_latency = first_telegram_chunk -
    #                         first_await_start.
    #   first_yield        -- this generator handed its first (possibly
    #                         truncated) chunk to the consumer. This is NOT
    #                         the HTTP first byte: ASGI send happens after.
    def _stage(name: str) -> None:
        if stages is not None and t_route is not None:
            stages[name] = (time.perf_counter() - t_route) * 1000

    it = _open_iter(client, msg, start=start, end=end, file_size=file_size)
    _stage("iter_created")
    sent = 0
    chunks = 0
    exhausted_cleanly = False
    first_iter_done = False
    try:
        while True:
            if not first_iter_done:
                # explicit first __anext__: isolates the GetFile round-trip
                _stage("first_await_start")
            try:
                chunk = await it.__anext__()
            except StopAsyncIteration:
                exhausted_cleanly = True
                break
            if not first_iter_done:
                _stage("first_telegram_chunk")
                first_iter_done = True
            if sent >= total:
                break
            data = chunk if isinstance(chunk, (bytes, bytearray)) \
                else bytes(chunk)
            take = min(len(data), total - sent)
            if take > 0:
                chunks += 1
                sent += take
                if chunks == 1:
                    _stage("first_yield")  # just before handing the chunk on
                yield data[:take]
    finally:
        await _close(it)
        if log_id:
            log.info("media stream %s: sent=%d/%d chunks=%d", log_id,
                     sent, total, chunks)
        if exhausted_cleanly and sent < total:
            # 3.14.0: NEVER end a promised Content-Length silently — raise
            # so the HTTP layer aborts the connection and the player gets a
            # network error it can recover from (fresh Range request).
            # ONLY on a clean exhaustion: an exception from the transfer
            # itself must propagate UNMASKED (finally-raise would replace it).
            raise StreamIncomplete(
                f"telegram transfer ended early: {sent}/{total} bytes "
                f"({chunks} chunks)")
