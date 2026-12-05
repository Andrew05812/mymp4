"""Processing pipeline: turns a claimed queue task into a delivered media.

Re-fetches the original Telegram message by id (so the queue survives
restarts), applies the effective rules, enforces dedup, renders the caption
and forwards to the destination topic. Albums are sent as one group where
Telegram permits it, with a documented per-item fallback.
"""
from __future__ import annotations

import asyncio
import logging

from telethon.errors import FloodWaitError

from app.core import rules
from app.core.events import Ev

log = logging.getLogger("tg-video.processor")

ALBUM_SETTLE = 1.5      # seconds to wait for album siblings to arrive
ALBUM_WINDOW = 60       # message-id window used to collect an album


class VideoProcessor:
    def __init__(self, *, resolver, is_sent, mark_sent, events, target_chat,
                 category_of, category_topic, category_name, source_info,
                 sink):
        self.resolver = resolver
        self.is_sent = is_sent
        self.mark_sent = mark_sent
        self.events = events
        self.target_chat = target_chat
        self.category_of = category_of          # source_id -> category_id|None
        self.category_topic = category_topic    # category_id -> topic_id
        self.category_name = category_name      # category_id -> name
        self.source_info = source_info          # source_id -> (title, username)|None
        self.sink = sink

    def _emit(self, etype, **kw):
        try:
            self.events.record(etype, **kw)
        except Exception:
            pass

    async def _fetch(self, client, source_id: int, msg_id: int):
        try:
            return await client.get_messages(source_id, ids=msg_id)
        except Exception as exc:
            log.warning("get_messages failed source=%s/%s: %s", source_id, msg_id, exc)
            return None

    async def _fetch_album(self, client, source_id: int, grouped_id: int,
                           anchor: int):
        lo = max(1, anchor - ALBUM_WINDOW)
        hi = anchor + ALBUM_WINDOW
        try:
            msgs = await client.get_messages(source_id, ids=range(lo, hi + 1))
        except Exception:
            return []
        out = [m for m in (msgs or []) if m is not None
               and getattr(m, "grouped_id", None) == grouped_id]
        out.sort(key=lambda m: m.id)
        return out

    async def process(self, client, queue, task) -> str:
        source_id = int(task["source_id"])
        msg_id = int(task["tg_msg_id"])
        category_id = self.category_of(source_id)

        msg = await self._fetch(client, source_id, msg_id)
        if msg is None:
            # queue.fail(permanent) is the single source of the lifecycle event
            # (video.dead_letter). We do NOT emit a second video.delivery_failed:
            # that would show one lost video twice in History and blur the
            # "permanently failed" signal. The reason ("message not found") is
            # already captured on the queue row's last_error.
            queue.fail(int(task["id"]), error="message not found", permanent=True)
            return "dead_letter"

        allowed, reason = self.resolver.evaluate_message(
            msg, source_id=source_id, category_id=category_id)
        if not allowed:
            queue.complete(int(task["id"]))
            self._emit(Ev.VIDEO_FILTERED, source_id=source_id, tg_msg_id=msg_id,
                       source_title=self._title(source_id), queue_task_id=int(task["id"]),
                       status="filtered", detail=reason)
            return "filtered"

        if self.is_sent(source_id, msg_id):
            queue.complete(int(task["id"]))
            self._emit(Ev.VIDEO_DUPLICATE, source_id=source_id, tg_msg_id=msg_id,
                       queue_task_id=int(task["id"]), status="duplicate")
            return "duplicate"

        topic_id = self.category_topic(category_id) if category_id else None
        if topic_id is None:
            queue.fail(int(task["id"]), error="no destination topic", permanent=True)
            return "failed"

        grouped_id = getattr(msg, "grouped_id", None)
        if grouped_id and task.get("grouped_id"):
            await asyncio.sleep(ALBUM_SETTLE)
            album = await self._fetch_album(client, source_id, int(grouped_id), msg_id)
            if len(album) > 1:
                return await self._send_album(client, queue, task, msg, album,
                                              source_id, category_id, topic_id)
        return await self._send_single(client, queue, task, msg, source_id,
                                       category_id, topic_id)

    def _title(self, source_id: int) -> str | None:
        info = self.source_info(source_id)
        return info[0] if info else None

    def _caption(self, msg, source_id: int, category_id: int | None) -> str:
        cfg = self.resolver.effective(source_id, category_id)
        info = self.source_info(source_id)
        title, username = (info if info else (None, None))
        now = msg.date
        date_str = now.strftime("%d.%m.%Y") if now else ""
        time_str = now.strftime("%H:%M") if now else ""
        cname = self.category_name(category_id) if category_id else ""
        link = f"https://t.me/{username}" if username else ""
        vars_ = rules.caption_vars(
            source_title=title or "", source_username=username or "",
            date=date_str, time=time_str,
            original_caption=getattr(msg, "text", "") or "",
            category=cname or "", source_link=link)
        return rules.apply_caption(cfg, getattr(msg, "text", "") or "", vars_)

    async def _send_single(self, client, queue, task, msg, source_id,
                           category_id, topic_id) -> str:
        tid = int(task["id"])
        caption = self._caption(msg, source_id, category_id)
        # Enter the `sending` phase; if we crash mid-send, recovery will move
        # this task to delivery_unknown instead of blindly re-sending.
        queue.start_delivery(tid)
        try:
            res = await self.sink.send_file(self.target_chat, msg.media,
                                            caption=caption, reply_to=topic_id)
        except FloodWaitError as exc:
            # queue.fail() emits the single video.retry event for this attempt;
            # we do not emit a second one (would double-count the retry in History).
            queue.fail(tid, error=f"FloodWait {exc.seconds}")
            return "retry_wait"
        except Exception as exc:
            # A transient send error is a RETRY, not a delivery failure. queue.fail()
            # emits the single video.retry event. Emitting video.delivery_failed here
            # (status retry_wait) made one transient attempt look like a permanent
            # failure in History, so we rely on queue.fail's event only.
            queue.fail(tid, error=str(exc)[:300])
            return "retry_wait"
        delivered_id = getattr(res, "id", None)
        self.mark_sent(source_id, int(task["tg_msg_id"]))
        queue.complete(tid, destination=self.target_chat,
                       delivered_msg_id=delivered_id)
        self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                   tg_msg_id=int(task["tg_msg_id"]),
                   source_title=self._title(source_id), queue_task_id=tid,
                   dest_chat=self.target_chat, status="delivered",
                   detail=f"dest_msg={delivered_id}" if delivered_id else None)
        return "succeeded"

    async def _send_album(self, client, queue, task, anchor, album, source_id,
                          category_id, topic_id) -> str:
        tid = int(task["id"])
        caption = self._caption(anchor, source_id, category_id)
        media = [m.media for m in album if m.media is not None]
        queue.start_delivery(tid)
        try:
            await self.sink.send_album(self.target_chat, media,
                                       caption=caption, reply_to=topic_id)
            for m in album:
                self.mark_sent(source_id, int(m.id))
            queue.complete(tid, destination=self.target_chat)
            self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                       tg_msg_id=int(task["tg_msg_id"]), queue_task_id=tid,
                       dest_chat=self.target_chat, status="delivered",
                       detail=f"album of {len(album)}")
            return "succeeded"
        except FloodWaitError as exc:
            # FloodWait = the request was REJECTED before delivery (safe to
            # retry; nothing was sent). queue.fail() emits the single retry event.
            queue.fail(tid, error=f"FloodWait {exc.seconds}")
            return "retry_wait"
        except Exception as exc:
            # D-357-2: an album send is ONE atomic SendMultiMediaRequest. On a
            # failure we CANNOT prove whether Telegram committed the batch (a
            # timeout/crash can mean the album WAS delivered but the ack was
            # lost). The old code blindly fell back to _send_single(anchor),
            # which RE-SENT the anchor -> a duplicate in the destination.
            # Instead of a blind re-send, record an honest `delivery_unknown`:
            # the operator can confirm the destination and explicitly
            # verify_and_retry. claim() never auto-reclaims delivery_unknown,
            # so there is no blind re-send and no infinite retry.
            log.warning("album send failed (%s); marking delivery_unknown "
                        "(no blind re-send)", exc)
            queue.mark_unknown(tid, reason=f"album send unconfirmed: {str(exc)[:180]}")
            return "delivery_unknown"
