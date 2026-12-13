"""Real post capture from the Telegram message flow (3.7.1).

This is the piece that was missing in 3.7.0: posts only ever appeared in the
content library because a test seeded them. Here every qualifying message that
arrives from a watched source is captured into the ``PostStore`` — for ALL
content types (video, photo, album, document, animation, link, text), not just
forwarded videos.

Album handling
-------------
Telegram delivers a media group (an album) as several separate
``NewMessage`` events sharing a ``grouped_id``, and they are NOT guaranteed to
arrive in order or at the same instant. The :class:`PostCapture` buffers them
by ``(source_id, grouped_id)`` and flushes them as ONE album post after a short
settling window. If a further item of the same group arrives before the window
closes, the timer is re-armed, so a slow item is still included. The result is
idempotent: re-capturing the same group returns the same post.

Media fidelity
--------------
Every item stores its Telegram ``file_id`` (plus ``file_name``/``file_size``
for documents) so the Mini App can download and show the REAL asset later
instead of a decorative icon.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .posts import Post, PostStore

log = logging.getLogger(__name__)

# Default settling window for a media group to finish arriving.
ALBUM_SETTLE_SECONDS = 3.0
# Telegram media groups are capped at 10 items; we never buffer more than this
# per group (defensive; Telegram enforces it).
MAX_ALBUM_ITEMS = 10


class PostCapture:
    """Buffers incoming messages and captures them as posts.

    Call :meth:`on_message` from the Telethon ``NewMessage`` handler. It is safe
    to call concurrently (messages from different sources are independent; the
    same album is serialized by its buffer).
    """

    def __init__(self, post_store: PostStore, *, album_timeout: float = ALBUM_SETTLE_SECONDS,
                 clock=time.time, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.store = post_store
        self.album_timeout = album_timeout
        self._clock = clock
        self._loop = loop
        self._buffers: dict[tuple[int, int], list] = {}
        self._timers: dict[tuple[int, int], asyncio.TimerHandle] = {}

    # -- public API --------------------------------------------------------
    async def on_message(self, message, *, source_id: int,
                         account_id: int | None = None) -> Post | None:
        """Capture one incoming message.

        Returns the captured :class:`Post` for single messages, or ``None`` when
        the message is part of an album that is still being gathered (the album
        post will appear after the settling window closes).
        """
        grouped_id = getattr(message, "grouped_id", None)
        if grouped_id is not None:
            return await self._on_album_item(message, source_id, account_id, grouped_id)
        post = self.store.capture_single(
            source_id=source_id,
            origin_chat=int(getattr(message, "chat_id", 0) or 0),
            origin_msg_id=int(getattr(message, "id", 0)),
            message=message,
            account_id=account_id,
        )
        return post

    async def _on_album_item(self, message, source_id: int, account_id, grouped_id) -> None:
        key = (source_id, int(grouped_id))
        buf = self._buffers.setdefault(key, [])
        mid = int(getattr(message, "id", 0))
        # Idempotent within the buffer: a re-delivered item is not added twice.
        if any(int(getattr(m, "id", 0)) == mid for m in buf):
            return None
        buf.append(message)
        # Telegram media groups are hard-capped at 10 items SERVER-SIDE, so a
        # larger buffer is impossible in practice; the guard is defensive and
        # now HONEST: a 3.13.0 T3.2 warning makes the (impossible) case
        # diagnosable instead of silently dropping a tail item.
        if len(buf) > MAX_ALBUM_ITEMS:
            buf.sort(key=lambda m: int(getattr(m, "id", 0)))
            dropped = len(buf) - MAX_ALBUM_ITEMS
            del buf[MAX_ALBUM_ITEMS:]
            log.warning(
                "album source=%s grouped=%s exceeded the Telegram 10-item "
                "media-group cap; keeping the first %d, dropping %d tail "
                "item(s) (should never happen)",
                source_id, grouped_id, MAX_ALBUM_ITEMS, dropped)
        self._arm_timer(key, account_id)
        return None

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        return self._loop

    def _arm_timer(self, key: tuple[int, int], account_id) -> None:
        if self.album_timeout <= 0:
            # Synchronous flush mode (tests / very low latency).
            self._timers.pop(key, None)
            self._get_loop().call_soon(self._flush_album, key, account_id)
            return
        h = self._timers.pop(key, None)
        if h is not None:
            h.cancel()
        self._timers[key] = self._get_loop().call_later(
            self.album_timeout, self._flush_album, key, account_id)

    def _flush_album(self, key: tuple[int, int], account_id) -> None:
        self._timers.pop(key, None)
        buf = self._buffers.pop(key, None)
        if not buf:
            return
        source_id, grouped_id = key
        try:
            anchor_chat = int(getattr(buf[0], "chat_id", 0) or 0)
            self.store.capture_album(
                source_id=source_id,
                origin_chat=anchor_chat,
                grouped_id=grouped_id,
                messages=buf,
                account_id=account_id,
            )
        except Exception:  # never let one bad album stop the pipeline
            log.exception("album capture failed for source=%s grouped=%s",
                          source_id, grouped_id)

    # -- control -----------------------------------------------------------
    def pending_groups(self) -> list[tuple[int, int, int]]:
        """Currently-gathering groups as (source_id, grouped_id, item_count).
        Useful for UI status and tests."""
        return [(sid, gid, len(buf)) for (sid, gid), buf in self._buffers.items()]

    def flush_all(self) -> int:
        """Immediately flush every pending group. Returns how many albums were
        captured. Used at shutdown and in tests."""
        n = 0
        for key in list(self._buffers.keys()):
            self._flush_album(key, None)
            n += 1
        return n

    def cancel_all(self) -> None:
        for h in self._timers.values():
            try:
                h.cancel()
            except Exception:
                pass
        self._timers.clear()
