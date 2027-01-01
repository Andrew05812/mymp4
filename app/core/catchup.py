"""3.27.5 — source gap catch-up (owner: «ты пропустил все посты за время
отключения — так не должно быть»).

Intake is purely event-driven (``events.NewMessage``). While the service is
down — crash, deploy, a burned Telegram session — every source post that
arrives in that window is lost forever: no events are queued anywhere.

Root fix: on startup (and on demand via ``POST /api/queue/catchup``) walk
every source's history BACKWARDS from the newest message and replay everything
NEWER than the last message we ever saw into the normal intake handler.

Watermark: ``MAX(origin_msg_id)`` per source (Telegram message ids are
monotonic per chat; ``posts.ts`` is capture time, not message time, so it
cannot be used here). Everything with a bigger id was missed and is replayed.

Safety: the whole intake path is idempotent (``db.is_sent`` gate,
``INSERT OR IGNORE INTO posts``, queue idempotency), so replaying an
already-known message is a no-op. Sources without any captured post are
skipped (their history is unbounded and not ours to backfill).
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger("tg-video.catchup")

# The intake handler contract: async (source_chat_id, account_id, message).
HandleFn = Callable[[int, int | None, Any], Awaitable[None]]


async def catchup_source(client: Any, chat_id: int, handle: HandleFn, *,
                         known_max_id: int, max_scan: int = 200) -> dict:
    """Replay one source's messages newer than ``known_max_id``.

    History walks newest-first (Telethon default). The walk stops at the
    watermark, at ``max_scan`` messages, or at the end of history.
    """
    out = {"chat": chat_id, "scanned": 0, "fed": 0,
           "error": None, "skipped": None}
    try:
        async for m in client.iter_messages(chat_id, limit=int(max_scan)):
            out["scanned"] += 1
            mid = int(getattr(m, "id", 0) or 0)
            if mid <= int(known_max_id):
                break
            await handle(chat_id, None, m)
            out["fed"] += 1
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return out


def watermarks(conn: Any) -> dict:
    """{source_id: max origin_msg_id} over everything ever captured."""
    rows = conn.execute(
        "SELECT source_id, MAX(origin_msg_id) FROM posts "
        "GROUP BY source_id").fetchall()
    out: dict = {}
    for r in rows:
        try:
            out[int(r[0])] = int(r[1] or 0)
        except (TypeError, ValueError):
            continue
    return out


async def catchup_all(client: Any, conn: Any, handle: HandleFn, *,
                      max_scan: int = 200,
                      only_chat: int | None = None) -> dict:
    """Catch up every configured source (or just ``only_chat``)."""
    if only_chat is not None:
        chats = [int(only_chat)]
    else:
        chats = [int(r[0]) for r in
                 conn.execute("SELECT channel_id FROM sources")]
    wms = watermarks(conn)
    results = []
    for chat_id in chats:
        wm = wms.get(chat_id, 0)
        if wm <= 0:
            results.append({"chat": chat_id, "scanned": 0, "fed": 0,
                            "error": None, "skipped": "no watermark"})
            continue
        results.append(await catchup_source(
            client, chat_id, handle, known_max_id=wm, max_scan=max_scan))
        done = results[-1]
        if done["fed"] or done["error"]:
            log.info("catchup chat=%s scanned=%d fed=%d err=%s",
                     chat_id, done["scanned"], done["fed"], done["error"])
    totals = {
        "sources": len(results),
        "scanned": sum(r["scanned"] for r in results),
        "fed": sum(r["fed"] for r in results),
        "errors": sum(1 for r in results if r["error"]),
        "skipped": sum(1 for r in results if r["skipped"]),
    }
    return {"ok": True, "totals": totals, "sources": results}


__all__ = ["HandleFn", "catchup_all", "catchup_source", "watermarks"]