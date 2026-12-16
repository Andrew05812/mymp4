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

from .intake import STAGE_CAPTURE
from .posts import Post, PostStore

log = logging.getLogger(__name__)

# Default settling window for a media group to finish arriving.
ALBUM_SETTLE_SECONDS = 3.0
# Telegram media groups are capped at 10 items SERVER-SIDE. The cap is NEVER
# enforced by deleting buffered items (that was silent data loss); an
# over-cap group is journalled as an intake anomaly and the AUTOMATIC send
# paths refuse it (permanent dead_letter with diagnostics).
MAX_ALBUM_ITEMS = 10


class PostCapture:
    """Buffers incoming messages and captures them as posts.

    Call :meth:`on_message` from the Telethon ``NewMessage`` handler. It is safe
    to call concurrently (messages from different sources are independent; the
    same album is serialized by its buffer).
    """

    def __init__(self, post_store: PostStore, *, album_timeout: float = ALBUM_SETTLE_SECONDS,
                 clock=time.time, loop: asyncio.AbstractEventLoop | None = None,
                 intake_store=None) -> None:
        self.store = post_store
        self.album_timeout = album_timeout
        self._clock = clock
        self._loop = loop
        self.intake_store = intake_store
        self._buffers: dict[tuple[int, int], list] = {}
        self._timers: dict[tuple[int, int], asyncio.TimerHandle] = {}
        self._overflow_journalled: set[tuple[int, int]] = set()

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
        # FR-03 (product-completion, P0): the buffer is NEVER truncated.
        # Telegram caps media groups at 10 items server-side, so >10 is an
        # ANOMALY: journal it once (source, grouped_id, count, positions) and
        # keep every item so nothing is silently lost. The automatic send
        # paths refuse an over-cap group (permanent dead_letter with
        # diagnostics); the operator sees the anomaly in the intake journal.
        if len(buf) > MAX_ALBUM_ITEMS:
            count = len(buf)
            key_now = (source_id, int(grouped_id))
            if key_now not in self._overflow_journalled:
                self._overflow_journalled.add(key_now)
                log.warning(
                    "album source=%s grouped=%s has %d items (> Telegram "
                    "10-item cap): keeping ALL items, auto-send will refuse "
                    "the group",
                    source_id, grouped_id, count)
            # Journal update on EVERY overflow (dedup by (source, anchor,
            # stage) keeps it ONE entry whose count stays current).
            if self.intake_store is not None:
                try:
                    self.intake_store.record(
                        stage="album_overflow", source_id=source_id,
                        tg_msg_id=int(getattr(buf[0], "id", 0)),
                        exc=RuntimeError(
                            f"album group has {count} items; Telegram "
                            f"allows at most {MAX_ALBUM_ITEMS} per media "
                            "group"),
                        detail={"grouped_id": int(grouped_id),
                                "item_count": count,
                                "overflow_positions": list(
                                    range(MAX_ALBUM_ITEMS, count)),
                                "item_msg_ids": sorted(
                                    int(getattr(m, "id", 0)) for m in buf)})
                except Exception:
                    log.exception("album_overflow journal failed")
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
        self._overflow_journalled.discard(key)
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
        except Exception as exc:  # never let one bad album stop the pipeline
            log.exception("album capture failed for source=%s grouped=%s",
                          source_id, grouped_id)
            # FR-03 (3.5): an async album-capture failure must NOT vanish
            # into the logs — journal it (dedup by (source, anchor msg,
            # stage) keeps a retry from becoming a second independent error).
            if self.intake_store is not None:
                try:
                    self.intake_store.record(
                        stage=STAGE_CAPTURE, source_id=source_id,
                        tg_msg_id=int(getattr(buf[0], "id", 0)),
                        exc=exc,
                        detail={"grouped_id": grouped_id,
                                "item_count": len(buf),
                                "item_msg_ids": sorted(
                                    int(getattr(m, "id", 0)) for m in buf),
                                "phase": "flush"})
                except Exception:
                    log.exception("album flush journal failed")

    # -- control -----------------------------------------------------------
    async def recover_album(self, client, source_id: int, grouped_id: int,
                            msg_ids, *, account_id=None):
        """FR-02/FR-03: re-capture a WHOLE album from the intake journal's
        recorded canonical id list.

        The generic retry (`on_message` per message) cannot rebuild an album:
        the settle timer could flush a partial composition between deliveries.
        This path is atomic instead: fetch EVERY recorded id in one call,
        verify existence / source membership / grouped_id / media, then a
        SINGLE canonical ``capture_album()`` write, then verify the stored
        result. Raises RuntimeError with exact diagnostics on any gap — the
        caller keeps the intake error OPEN unless full verification passed.

        Idempotent: capture_album() merges by (post_id, origin_msg_id), so a
        retry after a success neither duplicates nor destroys the composition,
        and a late sibling still merges into the canonical post.
        """
        ids = sorted({int(i) for i in (msg_ids or []) if i is not None})
        if not ids:
            raise RuntimeError("no item ids recorded for this album")
        msgs = await client.get_messages(source_id, ids=ids)
        by_id = {}
        for m in (msgs or []):
            if m is not None:
                by_id[int(getattr(m, "id", 0))] = m
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise RuntimeError(
                f"recovery impossible: message ids no longer available: "
                f"{missing}")
        bad_group = [i for i in ids
                     if int(getattr(by_id[i], "grouped_id", 0) or 0)
                     != int(grouped_id)]
        if bad_group:
            raise RuntimeError(
                f"recovery impossible: ids no longer in group {grouped_id}: "
                f"{bad_group}")
        no_media = [i for i in ids
                    if getattr(by_id[i], "media", None) is None]
        if no_media:
            raise RuntimeError(
                f"recovery impossible: album items without media: {no_media}")
        anchor = by_id[ids[0]]
        self.store.capture_album(
            source_id=source_id,
            origin_chat=int(getattr(anchor, "chat_id", 0) or 0),
            grouped_id=int(grouped_id),
            messages=[by_id[i] for i in ids],
            account_id=account_id)
        canon = self.store.get_by_grouped_id(source_id, int(grouped_id))
        have = {int(it["origin_msg_id"]) for it in (canon.items or [])} \
            if canon else set()
        gap = [i for i in ids if i not in have]
        if gap:
            raise RuntimeError(
                f"post-store verification failed after write; still missing: "
                f"{gap}")
        return canon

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
