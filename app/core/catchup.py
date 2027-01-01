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

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger("tg-video.catchup")

# The intake handler contract: async (source_chat_id, account_id, message).
HandleFn = Callable[[int, int | None, Any], Awaitable[None]]


async def catchup_source(client: Any, chat_id: int, handle: HandleFn, *,
                         known_max_id: int, max_scan: int = 200,
                         feed_cap: int | None = None) -> dict:
    """Replay one source's messages newer than ``known_max_id``.

    History walks newest-first (Telethon default). The walk stops at the
    watermark, at ``max_scan`` messages, at ``feed_cap`` fed messages
    (3.27.7 — paced backlog for never-captured sources) or at the end of
    history. ``last_fed_id`` is the SMALLEST id fed in this pass (the next
    pass continues below it).
    """
    out = {"chat": chat_id, "scanned": 0, "fed": 0,
           "error": None, "skipped": None, "last_fed_id": None}
    try:
        if feed_cap is not None:
            # 3.27.7 PACED mode (never-captured sources): the window starts
            # BELOW the known watermark and yields at most ``feed_cap``
            # messages per pass. Newer posts are covered by the live event
            # handler; this walk only backfills the backlog, so a huge
            # archive drains gradually instead of flooding the queue.
            kw: dict = {"limit": int(feed_cap)}
            if int(known_max_id) > 0:
                kw["max_id"] = int(known_max_id)
            async for m in client.iter_messages(chat_id, **kw):
                out["scanned"] += 1
                out["fed"] += 1
                out["last_fed_id"] = int(getattr(m, "id", 0) or 0)
                await handle(chat_id, None, m)
            return out
        async for m in client.iter_messages(chat_id, limit=int(max_scan)):
            out["scanned"] += 1
            mid = int(getattr(m, "id", 0) or 0)
            if mid <= int(known_max_id):
                break
            await handle(chat_id, None, m)
            out["fed"] += 1
            out["last_fed_id"] = mid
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


def soft_watermarks(conn: Any) -> dict:
    """3.27.7 — persisted walk watermark for sources with NO captured post.

    A never-captured source has no ``posts`` row, hence no DB watermark, and
    the old rule skipped it forever. The soft table records how far the
    paced backfill has walked down its history (see :func:`catchup_all`).
    """
    conn.execute("CREATE TABLE IF NOT EXISTS catchup_state ("
                 "source_id INTEGER PRIMARY KEY, wm INTEGER NOT NULL)")
    out: dict = {}
    for r in conn.execute("SELECT source_id, wm FROM catchup_state"):
        try:
            out[int(r[0])] = int(r[1] or 0)
        except (TypeError, ValueError):
            continue
    return out


def _save_soft_watermark(conn: Any, source_id: int, wm: int) -> None:
    conn.execute(
        "INSERT INTO catchup_state (source_id, wm) VALUES (?,?) "
        "ON CONFLICT(source_id) DO UPDATE SET wm=excluded.wm "
        "WHERE excluded.wm < catchup_state.wm OR catchup_state.wm IS NULL",
        (int(source_id), int(wm)))
    conn.commit()


async def catchup_all(client: Any, conn: Any, handle: HandleFn, *,
                      max_scan: int = 200,
                      only_chat: int | None = None,
                      skip_chats: tuple = (),
                      new_source_feed: int | None = 25) -> dict:
    """Catch up every configured source (or just ``only_chat``).

    ``skip_chats`` are never walked (3.27.7: the DESTINATION chat may sit in
    the sources table — replaying it would re-forward our own deliveries).
    ``new_source_feed`` paces the backlog of a never-captured source
    (default 25 messages per pass); ``None`` removes the cap.
    """
    if only_chat is not None:
        chats = [int(only_chat)]
    else:
        chats = [int(r[0]) for r in
                 conn.execute("SELECT channel_id FROM sources")]
    skip = {int(x) for x in skip_chats}
    wms = watermarks(conn)
    softs = soft_watermarks(conn)
    results = []
    for chat_id in chats:
        if chat_id in skip:
            results.append({"chat": chat_id, "scanned": 0, "fed": 0,
                            "error": None, "skipped": "skip-chat"})
            continue
        db_wm = wms.get(chat_id, 0)
        wm = max(db_wm, softs.get(chat_id, 0))
        # 3.27.7: a never-captured source (no posts row → no DB watermark)
        # gets a PACED walk of its recent window instead of a permanent
        # skip: ``new_source_feed`` messages per pass, the soft watermark
        # records how far the walk got and the next pass continues below.
        res = await catchup_source(
            client, chat_id, handle, known_max_id=wm,
            max_scan=max_scan,
            feed_cap=None if db_wm > 0 else new_source_feed)
        if db_wm <= 0 and res["last_fed_id"]:
            _save_soft_watermark(conn, chat_id, res["last_fed_id"])
        results.append(res)
        done = res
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


async def run_once(client: Any, conn: Any, handle: HandleFn, *,
                   max_scan: int = 200,
                   only_chat: int | None = None) -> dict:
    """Alias of :func:`catchup_all` — the unit the periodic loop drives."""
    return await catchup_all(client, conn, handle, max_scan=max_scan,
                             only_chat=only_chat)


async def catchup_loop(client: Any, conn: Any, handle: HandleFn, *,
                       interval: float = 900.0, max_scan: int = 200,
                       connect_timeout: float = 300.0,
                       skip_chats: tuple = ()) -> None:
    """Periodic gap catch-up (3.27.6 — owner: «автопроверка отправки … на
    случай отключения интернета или аккаунта»). The startup pass covers a
    RESTART; this loop also covers a service that stays UP while Telegram is
    unreachable for a long window (degraded mode) — every ``interval``
    seconds it re-walks the sources and replays anything missed. Gated on a
    live connection; failures are logged, never fatal."""
    while True:  # infinite by design; cancelled at shutdown like frame loop
        connected = False
        waited = 0.0
        while waited < connect_timeout:
            try:
                c = client.is_connected()
                if hasattr(c, "__await__"):  # async fakes/variants
                    c = await c
                if c:
                    connected = True
                    break
            except Exception:
                pass
            await asyncio.sleep(5)
            waited += 5
        if not connected:
            log.warning("catch-up pass skipped: telegram not connected "
                        "(waited %.0fs)", connect_timeout)
        else:
            try:
                report = await catchup_all(client, conn, handle,
                                           max_scan=max_scan,
                                           skip_chats=skip_chats)
                t = report["totals"]
                if t["fed"] or t["errors"]:
                    log.info("catch-up pass: %s", t)
            except Exception:
                log.exception("catch-up pass failed")
        await asyncio.sleep(max(30.0, float(interval)))


__all__ = ["HandleFn", "catchup_all", "catchup_loop", "catchup_source",
           "run_once", "soft_watermarks", "watermarks"]