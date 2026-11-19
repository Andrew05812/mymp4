"""tg-video: FastAPI Mini App + Telethon source watcher.

Wires the injected API factory together with a live Telegram client:
  * enumerates channels and groups (sources) on demand,
  * forwards qualifying videos from assigned sources into forum topics,
  * serves the Mini App control panel on loopback :8080.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time

import uvicorn
from fastapi import Header
from telethon import events

import config
from app.api import build_app
from app.core import forward, sources
from app.core.auth import TelegramAuth
from app.core.avatars import AvatarCache
from app.core.db import Database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("tg-video")

_bot = config.required_env("BOT_TOKEN")
_bot_tokens = [*[_bot], *config.optional_env_list("BOT_TOKENS_EXTRA")]
OWNER_ID = int(config.required_env("OWNER_ID"))
TARGET_CHAT = int(config.required_env("TARGET_CHAT"))
PORT = config.int_env("PORT", 8080)
INIT_DATA_MAX_AGE = config.int_env("INIT_DATA_MAX_AGE_SECONDS", 3600)

client = config.make_telegram_client()
auth = TelegramAuth(_bot_tokens, OWNER_ID, INIT_DATA_MAX_AGE)

db_conn = sqlite3.connect(config.DATA_DIR / "data.db", check_same_thread=False, timeout=30)
db_lock = threading.RLock()
db = Database(db_conn)

cache = sources.SourceCache(ttl=300.0)
avatar_cache = AvatarCache(config.DATA_DIR, max_concurrent=3)
_refresh_lock = asyncio.Lock()

async def refresh_sources() -> int:
    """Enumerate dialogs and rebuild the source cache. Returns item count."""
    if _refresh_lock.locked():
        return len(cache.get())
    async with _refresh_lock:
        items = await sources.enumerate_sources(client)
        cache.set(items)
        log.info("Sources refreshed: %s items", len(items))
        return len(items)

app = build_app(database=db, auth=auth, tg_client=client,
                root_dir=config.ROOT_DIR, source_cache=cache, refresher=refresh_sources,
                avatar_cache=avatar_cache)


@app.get("/api/refresh")
async def api_refresh(x_init_data: str = Header(default="", alias="X-Init-Data")):
    auth.verify(x_init_data)
    count = await refresh_sources()
    return {"ok": True, "count": count, "updated": time.time()}


class TelegramSink:
    """Adapter from forward logic to the live Telethon client."""
    async def send_file(self, chat, media, *, caption, reply_to):
        return await client.send_file(
            chat, media, caption=caption, reply_to=reply_to)


_sink = TelegramSink()


def _route_for(chat_id):
    with db_lock:
        # Archive has higher priority than category: an archived source is
        # never forwarded even if it has an assigned category.
        if db.is_archived(chat_id):
            return None
        row = db.conn.execute(
            "SELECT c.topic_id, c.min_seconds FROM sources s "
            "JOIN categories c ON c.id=s.category_id WHERE s.channel_id=?",
            (chat_id,),
        ).fetchone()
    if row is None:
        return None
    return {"topic_id": row["topic_id"], "min_seconds": row["min_seconds"],
            "_target_chat": TARGET_CHAT}


@client.on(events.NewMessage())
async def on_new_message(event):
    """Forward qualifying videos from assigned channels and groups."""
    route = _route_for(event.chat_id)
    if route is None:
        return
    await forward.forward_video_event(
        event, route, sink=_sink,
        is_sent=db.is_sent, mark_sent=db.mark_sent,
    )


async def main() -> None:
    log.info("Connecting Telethon through local Flowseal MTProto proxy...")
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise RuntimeError(
            "Telegram session is not authorized. Run 'python login_qr.py' once."
        )
    me = await client.get_me()
    log.info("Telegram user session authorized (user_id=%s)", me.id)

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="info", access_log=False)
    )
    server_task = asyncio.create_task(server.serve(), name="tg-video-api")
    telegram_task = asyncio.create_task(
        client.run_until_disconnected(), name="tg-video-telegram"
    )
    try:
        done, _pending = await asyncio.wait(
            {server_task, telegram_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            await task
        if telegram_task in done and not server_task.done():
            raise RuntimeError("Telethon disconnected unexpectedly")
    finally:
        server.should_exit = True
        for task in (server_task, telegram_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(server_task, telegram_task, return_exceptions=True)
        if client.is_connected():
            await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
