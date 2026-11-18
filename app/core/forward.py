"""Video detection and forwarding logic (no real Telegram I/O here).

Pure, synchronous helpers plus an async dispatcher that a Telethon handler
calls with a small sink adapter, so the logic is unit-testable without a
live session.
"""
from __future__ import annotations

import asyncio
import logging

from telethon.errors import FloodWaitError

log = logging.getLogger("tg-video.forward")


def is_video_message(message) -> bool:
    """True only for a real video (not gif, not video_note, not plain doc)."""
    return bool(
        message and message.video and not message.gif and not message.video_note
    )


def video_duration(message) -> int:
    file = getattr(message, "file", None)
    if file is None:
        return 0
    return int(getattr(file, "duration", 0) or 0)


def passes_min_duration(message, min_seconds: int) -> bool:
    return video_duration(message) >= int(min_seconds or 0)


def _is_ignorable(event) -> bool:
    # Never forward our own outgoing messages or private conversations.
    if getattr(event, "outgoing", False):
        return True
    return getattr(event, "is_private", None) is True


async def forward_video_event(event, route, *, sink, is_sent, mark_sent=None,
                              retries: int = 2) -> bool:
    """Forward one video message into a forum topic.

    Returns True when it was forwarded (or already handled); False otherwise.
    The dedup row is written only after a successful upload so a transient
    Telegram failure does not permanently suppress the video.
    """
    if _is_ignorable(event):
        return False

    message = event.message
    if not is_video_message(message):
        return False

    chat_id = event.chat_id
    msg_id = getattr(message, "id", None) or getattr(event, "id", None) or 0

    if is_sent(chat_id, msg_id):
        return False

    if not passes_min_duration(message, route["min_seconds"]):
        return False

    if mark_sent is None:
        def _noop_mark(c, m):
            pass
        mark_sent = _noop_mark

    # Send with a small retry budget; only mark sent after confirmation.
    for attempt in range(retries):
        try:
            await sink.send_file(
                route.get("_target_chat", route.get("target_chat", 0)),
                message.media,
                caption=message.text or "",
                reply_to=route["topic_id"],
            )
            mark_sent(chat_id, msg_id)
            log.info("Forwarded video source=%s/%s topic=%s", chat_id, msg_id, route["topic_id"])
            return True
        except FloodWaitError as exc:
            if attempt < retries - 1:
                log.warning("Telegram FloodWait: sleeping %s seconds", exc.seconds)
                await asyncio.sleep(min(int(exc.seconds), 30))
            else:
                log.error("FloodWait repeated for message %s/%s", chat_id, msg_id)
        except Exception:
            log.exception("Failed to forward message %s/%s", chat_id, msg_id)
            return False
    return False
