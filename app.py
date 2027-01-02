"""tg-video: FastAPI Mini App + Telethon source watcher with a durable queue.

The NewMessage handler enqueues qualifying media into a persistent queue; a
background worker re-fetches each message, applies the effective rules,
enforces dedup and forwards to the destination topic. Event history, pause
state and admin audit are recorded in SQLite. On startup the queue recovers
any tasks left mid-flight from a previous run.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import signal
import threading

import uvicorn
from telethon import errors as _tel_errors
from telethon import events

import config
from app.api import build_app
from app.core import forward, sources
from app.core import rules as _rules
from app.core.account_manager import AccountManager
from app.core.accounts import AccountStore
from app.core.auth import TelegramAuth
from app.core.avatars import AvatarCache
from app.core.capture import PostCapture
from app.core.db import Database, ThreadLocalConnection
from app.core.events import Ev, EventLog
from app.core.intake import STAGE_CAPTURE, STAGE_ENQUEUE, IntakeErrorStore
from app.core.password_auth import Access
from app.core.pause import PauseStore
from app.core.posts import PostStore
from app.core.processor import VideoProcessor
from app.core.queue import Queue
from app.core.rules import RuleResolver

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tg-video")

_bot = config.required_env("BOT_TOKEN")
_bot_tokens = [_bot, *config.optional_env_list("BOT_TOKENS_EXTRA")]
OWNER_ID = int(config.required_env("OWNER_ID"))
TARGET_CHAT = int(config.required_env("TARGET_CHAT"))
PORT = config.int_env("PORT", 8080)
INIT_DATA_MAX_AGE = config.int_env("INIT_DATA_MAX_AGE_SECONDS", 3600)

QUEUE_MAX_PARALLEL = config.int_env("QUEUE_MAX_PARALLEL", 2)
QUEUE_MAX_ATTEMPTS = config.int_env("QUEUE_MAX_ATTEMPTS", 3)
QUEUE_BASE_BACKOFF = config.float_env("QUEUE_BASE_BACKOFF", 120.0)
QUEUE_LEASE_SECONDS = config.float_env("QUEUE_LEASE_SECONDS", 600.0)
QUEUE_POLL_INTERVAL = config.float_env("QUEUE_POLL_INTERVAL", 3.0)
NOTIFY_ENABLED = (os.getenv("NOTIFY_ENABLED", "1").strip().lower() in ("1", "true", "yes", ""))
NOTIFY_INTERVAL = config.float_env("NOTIFY_INTERVAL", 900.0)
# 3.27.0: background frame backfill for delivered single videos (owner:
# «ко всем одиночным видео нужно делать кадр … без загрузки видео»). On by
# default; FRAME_BACKFILL=0 disables it completely.
FRAME_BACKFILL = os.environ.get("FRAME_BACKFILL", "1") != "0"
FRAME_BACKFILL_INTERVAL = config.float_env("FRAME_BACKFILL_INTERVAL", 30.0)
FRAME_BACKFILL_BATCH = config.int_env("FRAME_BACKFILL_BATCH", 20)
FRAME_BACKFILL_CONCURRENCY = config.int_env("FRAME_BACKFILL_CONCURRENCY", 4)
# 3.10.1 closeout (reliability): bounded first Telegram connect. On timeout the
# API starts in degraded mode (telegram_connected=false, delivery paused) and
# keeps reconnecting in the background instead of holding the whole product
# hostage while a DC route is degraded (observed 2026-12-12: DC2 unreachable
# 20+ min, direct WS and the CF fallback both timing out — the port stayed
# closed and the Mini App was fully down with the proxy).
TG_CONNECT_TIMEOUT = config.float_env("TG_CONNECT_TIMEOUT", 30.0)
# Delay between whole-connect attempts when a connect() attempt itself fails.
TG_RECONNECT_DELAY = config.float_env("TG_RECONNECT_DELAY", 10.0)

client = config.make_telegram_client()

# 3.7.0: password-gated access + multi-account. The password hash is set via
# the admin `settings` table (or a one-time setup command); AUTH_REQUIRED gates
# the API behind an active access grant. Frame output lives under data/frames.
AUTH_REQUIRED = (os.getenv("AUTH_REQUIRED", "0").strip().lower() in ("1", "true", "yes"))
# Multi-user access (3.7.2): allow several Telegram users to share one catalog,
# each gated by the per-user password grant. Only relaxed when the password gate
# is active, so an AUTH_REQUIRED-off deployment stays owner-only (no widening).
AUTH_MULTI_USER = (os.getenv("AUTH_MULTI_USER", "0").strip().lower() in ("1", "true", "yes"))
# 3.9.0 / FR-10: open access -- any Telegram identity proven by a valid WebApp
# initData may attempt the shared password (no pre-allow-listing). Default ON.
# Set AUTH_OPEN_ACCESS=0 to restore the legacy locked-down allow-list model.
AUTH_OPEN_ACCESS = (os.getenv("AUTH_OPEN_ACCESS", "1").strip().lower() not in ("0", "false", "no", "off"))
# 3.9.0 / FR-10 §5: embedded Mini App launcher bot. DEFAULT OFF so production
# behaviour is unchanged and there is no second poller on the token. When on,
# tg-video runs its own Bot API long-poller (/start -> Mini App button; the
# Mini App's own auth gate enforces the password). Requires MINI_APP_URL. Only
# enable it if the token is tg-video's own (not shared with another poller).
BOT_RUN = (os.getenv("BOT_RUN", "0").strip().lower() in ("1", "true", "yes"))
MINI_APP_URL = os.getenv("MINI_APP_URL", "").strip()
ENFORCE_OWNER = (not AUTH_MULTI_USER) or (not AUTH_REQUIRED)
auth = TelegramAuth(_bot_tokens, OWNER_ID, INIT_DATA_MAX_AGE, enforce_owner=ENFORCE_OWNER)
FRAME_DIR = config.DATA_DIR / "frames"
FRAME_DIR.mkdir(parents=True, exist_ok=True)
# 2026-12-11: short-lived media-streaming tickets for native <video> playback
# (the media endpoint accepts them in place of X-Init-Data, which a <video>
# element cannot send). Domain-separated HMAC of the bot token: no new secret
# to manage; tickets are bound to one (post, pos) and expire after 15 minutes.
MEDIA_TICKET_KEY = hmac.new(_bot.encode("utf-8"),
                            b"tg-video:media-ticket-v1", hashlib.sha256).digest()

db_conn = ThreadLocalConnection(config.DATA_DIR / "data.db", timeout=30)
db_lock = threading.RLock()
db = Database(db_conn)

event_log = EventLog(db_conn)
work_queue = Queue(db_conn, eventlog=event_log, worker_id="worker1",
                   max_attempts=QUEUE_MAX_ATTEMPTS, base_backoff=QUEUE_BASE_BACKOFF,
                   lease_seconds=QUEUE_LEASE_SECONDS)
pause_store = PauseStore(db_conn)
rule_resolver = RuleResolver(db_conn)
intake_store = IntakeErrorStore(db_conn)

cache = sources.SourceCache(ttl=300.0)
avatar_cache = AvatarCache(config.DATA_DIR, max_concurrent=3)
post_store = PostStore(db_conn)
# FR-03: async album-capture failures and >10-item anomalies are journalled
# into the intake journal so the operator can see and act on them.
post_capture = PostCapture(post_store, intake_store=intake_store)
# 3.7.5: the owner (OWNER_ID) is implicit in the allow-list; when set, every
# other user must have an allowed_users row to pass the password gate.
access = Access(db_conn, owner_id=OWNER_ID, open_access=AUTH_OPEN_ACCESS)
account_store = AccountStore(db_conn)
_refresh_lock = asyncio.Lock()


def _source_account_of(chat_id) -> int | None:
    """Which account owns this source (None == unassigned/primary). Used by the
    per-account client filter so a secondary account only handles its own
    sources."""
    with db_lock:
        row = db_conn.execute(
            "SELECT account_id FROM sources WHERE channel_id=?", (chat_id,)).fetchone()
        return row[0] if row else None


def _make_real_client(session_name: str):
    """Production client factory: a real Telethon client over the MTProxy, one
    session file per account. Tests/E2E inject a stand-in instead."""
    return config.make_telegram_client(session_name)


account_manager = AccountManager(
    account_store, _make_real_client,
    on_event=lambda acc_id, msg: _handle_incoming(msg.chat_id, acc_id, msg),
    source_account_of=_source_account_of)


async def refresh_sources() -> int:
    if _refresh_lock.locked():
        return len(cache.get())
    async with _refresh_lock:
        items = await sources.enumerate_sources(client)
        cache.set(items)
        log.info("Sources refreshed: %s items", len(items))
        return len(items)


async def _intake_readd(row: dict) -> None:
    """Safely re-add an intake-journalled failure (FR-02).

    Raises on failure — the ops endpoint re-journals and returns 409. The
    re-enqueue path is deduplicated by Queue.enqueue itself (an already
    active/succeeded task is never duplicated).
    """
    import json as _json
    stage = row.get("stage")
    src = row.get("source_id")
    msg_id = row.get("tg_msg_id")
    if not src or not msg_id:
        raise RuntimeError("insufficient context to re-add this message")
    if stage == "queue_enqueue":
        d = _json.loads(row.get("detail") or "{}")
        work_queue.enqueue(
            src, msg_id, grouped_id=d.get("grouped_id"),
            media_type=d.get("media_type") or "video",
            destination=TARGET_CHAT, source_title=row.get("source_title"),
            account_id=row.get("account_id"), correlation=d.get("correlation"))
        return
    if stage == "capture":
        d = _json.loads(row.get("detail") or "{}")
        ids = d.get("item_msg_ids") or []
        gid = d.get("grouped_id")
        cl = account_manager.client_for(row.get("account_id"))
        if gid is not None and d.get("phase") == "flush" and ids:
            # FR-02/FR-03: an album-capture failure must be recovered WHOLE —
            # re-feeding one message through on_message() could flush a
            # partial composition. Atomic recovery by the recorded id list.
            await post_capture.recover_album(
                cl, src, int(gid), ids, account_id=row.get("account_id"))
            return
        msg = await cl.get_messages(src, ids=msg_id)
        if msg is None:
            raise RuntimeError("source message is no longer available")
        await post_capture.on_message(msg, source_id=src,
                                      account_id=row.get("account_id"))
        return
    if stage == "album_overflow":
        # Defensive: the ops endpoint refuses this stage before re-add, but a
        # direct call must not silently "recover" an over-cap group.
        raise RuntimeError(
            "album group exceeds the Telegram 10-item cap; retry cannot fix "
            "the anomaly (hide the record or handle the post manually)")
    raise RuntimeError(f"unknown intake stage: {stage}")


# 3.27.5: source gap catch-up — replay source posts missed while the service
# was down (event-driven intake loses everything during a downtime window).
# Enabled by default; CATCHUP=0 disables the STARTUP pass (the manual
# /api/queue/catchup endpoint stays available either way).
CATCHUP = os.environ.get("CATCHUP", "1") != "0"
CATCHUP_MAX_SCAN = config.int_env("CATCHUP_MAX_SCAN", 200)
CATCHUP_INTERVAL = config.float_env("CATCHUP_INTERVAL", 900.0)
# 3.27.15: Telegram shows an album caption only under its FIRST item, so
# album items 2..N look like posts without the owner's description. ON by
# default: every album element is delivered as its own captioned post.
# ALBUM_INDIVIDUAL=0 restores the grouped send.
ALBUM_INDIVIDUAL = os.environ.get("ALBUM_INDIVIDUAL", "1") != "0"


async def _catchup_handle(chat_id, account_id, message):
    # Late binding: _handle_incoming is defined below build_app().
    await _handle_incoming(chat_id, account_id, message)


app = build_app(database=db, auth=auth, tg_client=client,
                root_dir=config.ROOT_DIR, source_cache=cache,
                refresher=refresh_sources, avatar_cache=avatar_cache,
                events=event_log, queue=work_queue, pause_store=pause_store,
                rule_resolver=rule_resolver, db_lock=db_lock,
                post_store=post_store, access=access,
                account_store=account_store, account_manager=account_manager, frame_dir=FRAME_DIR,
                auth_required=AUTH_REQUIRED, target_chat=TARGET_CHAT,
                media_ticket_key=MEDIA_TICKET_KEY,
                intake_store=intake_store, intake_readd=_intake_readd,
                catchup_handle=_catchup_handle)


class TelegramSink:
    async def send_file(self, chat, media, *, caption, reply_to):
        # 3.15.4: captions carry Telegram markdown-ish text (**bold**,
        # [link](url), …). Convert to SAFE HTML (escaped first) and send with
        # parse_mode=HTML so the published message is actually formatted.
        # 3.27.10: to_telegram_html strips the Mini App data-ext marker —
        # Telegram's parser does not know it and anchors degraded to plain
        # text (owner: «гиперссылки отображаются обычными ссылками»).
        # Plain captions pass through unchanged (only &<> get escaped).
        from app.core.rich_text import to_telegram_html
        return await client.send_file(
            chat, media,
            caption=to_telegram_html(caption) if caption else caption,
            parse_mode="HTML" if caption else None,
            reply_to=reply_to)

    async def send_album(self, chat, media, *, caption, reply_to):
        if not media:
            return None
        from app.core.rich_text import to_telegram_html
        return await client.send_file(
            chat, media,
            caption=to_telegram_html(caption) if caption else caption,
            parse_mode="HTML" if caption else None,
            reply_to=reply_to)

    async def edit_caption(self, chat, msg_id, caption) -> bool:
        """3.15.5: propagate an operator caption edit to an ALREADY published
        message (owner: «при изменении поста в мини аппке — менялось и там,
        где опубликовано»). Returns True on a confirmed Telegram ack; raises
        on failure so the caller can report an honest partial state."""
        from app.core.rich_text import to_telegram_html
        await client.edit_message(
            chat, msg_id,
            text=to_telegram_html(caption) if caption else "",
            parse_mode="HTML" if caption else None)


_sink = TelegramSink()


def _default_category_id() -> int | None:
    """3.27.12: uncategorized sources must NOT dead-letter every video.

    Prod finding (02.01): 134 posts from 8 sources with ``category_id``
    NULL were permanently failed with "no destination topic" — the owner
    saw them as MISSING posts. Route them to the owner's general bucket
    (the category named ``rule.default_category``, default "Global" →
    topic «Общаг») so every captured video is delivered WITH the owner's
    description. Falls back to the historical NULL (dead-letter) when no
    such category exists.
    """
    try:
        with db_lock:
            return db.default_category()
    except Exception:
        return None


def _category_of(source_id):
    with db_lock:
        cid = db.assignment_for(source_id)
    if cid is not None:
        return cid
    # 3.27.12: unassigned source — deliver to the general bucket instead
    # of dead-lettering (owner: 100% of posts must carry his caption).
    return _default_category_id()


def _category_topic(category_id):
    with db_lock:
        c = db.get_category(category_id)
        return c["topic_id"] if c else None


def _category_name(category_id):
    with db_lock:
        c = db.get_category(category_id)
        return c["name"] if c else None


def _source_info(source_id):
    for s in cache.get():
        if s.id == source_id:
            return s.title, s.username
    return None


def _topics_provider():
    """FR-08 (3.10.0): (routing_mode, [Topic]) for the processor. Additive —
    the default mode is 'legacy' (single-target path unchanged)."""
    with db_lock:
        return db.get_routing_mode(), db.list_topics()


_tg_processor = VideoProcessor(
    resolver=rule_resolver, is_sent=db.is_sent, mark_sent=db.mark_sent,
    events=event_log, target_chat=TARGET_CHAT, category_of=_category_of,
    category_topic=_category_topic, category_name=_category_name,
    source_info=_source_info, sink=_sink, topics_provider=_topics_provider,
    post_store=post_store, frame_dir=FRAME_DIR,
    individual_albums=ALBUM_INDIVIDUAL,
    content_dup=db.content_dup, content_register=db.content_register)


def _route_exists(chat_id):
    with db_lock:
        if db.is_archived(chat_id):
            return False
        return db.assignment_for(chat_id) is not None


def _safe_source_info(source_id):
    """_source_info that never raises (used on the intake-error path)."""
    try:
        return _source_info(source_id)
    except Exception:
        return None


async def _handle_incoming(source_id: int, account_id, message) -> None:
    """Shared capture + forward gate for every account's incoming messages.

    Called from the primary account's ``on_new_message`` AND from each secondary
    account's handler (via the AccountManager). ``account_id`` is None for the
    primary account (stored as NULL in the DB) or the real id for a secondary.
    """
    # 1) Capture every content type into the content library (video, photo,
    #    album, document, animation, link, text). Album items are buffered and
    #    flushed as ONE post after a short settling window. This is the real
    #    pipeline integration: posts now come from live Telegram, not just a
    #    test seed.
    try:
        await post_capture.on_message(message, source_id=source_id, account_id=account_id)
    except Exception as exc:
        log.exception("post capture failed for chat=%s", source_id)
        # FR-02: a capture failure must NOT vanish in the logs — journal it so
        # the operator can see, dismiss or safely re-add the message.
        intake_store.record(
            stage=STAGE_CAPTURE, source_id=source_id,
            tg_msg_id=getattr(message, "id", None), exc=exc,
            source_title=info0[0] if (info0 := _safe_source_info(source_id)) else None,
            account_id=account_id,
            detail={"grouped_id": getattr(message, "grouped_id", None),
                    "date": str(getattr(message, "date", ""))})
    # 2) Routing / forwarding.
    msg_id = getattr(message, "id", None) or 0
    grouped = getattr(message, "grouped_id", None)
    info = _source_info(source_id)
    # FR-08 (3.10.1): in "topics" mode EVERY captured content type is routed
    # through the Topic engine, so all of them enter the queue (photo,
    # video, album, document, text/link). Legacy mode keeps the historical
    # video-only path UNCHANGED below. Album items dedupe to ONE task per
    # group (correlation) so the processor sends the album intact exactly
    # once per destination.
    if db.get_routing_mode() == "topics":
        if not db.is_sent(source_id, msg_id):
            correlation = (f"topics-album:{source_id}:{grouped}"
                           if grouped else None)
            try:
                work_queue.enqueue(
                    source_id, msg_id, grouped_id=grouped,
                    media_type=_rules.classify_media(message),
                    destination=TARGET_CHAT,
                    source_title=info[0] if info else None,
                    account_id=account_id, correlation=correlation)
            except Exception as exc:
                log.exception("queue enqueue failed chat=%s msg=%s", source_id, msg_id)
                intake_store.record(
                    stage=STAGE_ENQUEUE, source_id=source_id, tg_msg_id=msg_id,
                    exc=exc, source_title=info[0] if info else None,
                    account_id=account_id,
                    detail={"grouped_id": grouped, "mode": "topics",
                            "media_type": _rules.classify_media(message),
                            "correlation": correlation})
        return
    # Legacy: only qualifying videos enter the work queue. (The library above
    # records everything regardless of the forwarding rules.)
    if not forward.is_video_message(message):
        return
    if db.is_sent(source_id, msg_id):
        return
    # enqueue() is the single authoritative emitter of `video.enqueued`
    # (create AND reclaim); the handler no longer records its own copy, which
    # used to double the event on reclaim (one re-detection -> two events).
    try:
        work_queue.enqueue(
            source_id, msg_id, grouped_id=grouped, media_type="video",
            destination=TARGET_CHAT, source_title=info[0] if info else None,
            account_id=account_id)
    except Exception as exc:
        log.exception("queue enqueue failed chat=%s msg=%s", source_id, msg_id)
        intake_store.record(
            stage=STAGE_ENQUEUE, source_id=source_id, tg_msg_id=msg_id,
            exc=exc, source_title=info[0] if info else None,
            account_id=account_id,
            detail={"grouped_id": grouped, "mode": "legacy", "media_type": "video"})


@client.on(events.NewMessage())
async def on_new_message(event):
    if getattr(event, "outgoing", False) or getattr(event, "is_private", None) is True:
        return
    chat_id = event.chat_id
    if not _route_exists(chat_id):
        return
    if pause_store.is_paused(chat_id):
        return
    # Primary account: account_id is None (== the primary / id=1 in the DB).
    await _handle_incoming(chat_id, None, event.message)


async def queue_worker() -> None:
    log.info("Queue worker started (parallel=%s)", QUEUE_MAX_PARALLEL)
    while True:
        try:
            if work_queue.is_paused():
                await asyncio.sleep(QUEUE_POLL_INTERVAL)
                continue
            # 3.10.1 closeout (reliability): never claim delivery tasks while
            # the primary client is disconnected (degraded startup or a
            # reconnect window): every send would just fail into retry_wait.
            # The queue is durable — work resumes automatically on reconnect.
            try:
                _conn = client.is_connected()
                if hasattr(_conn, "__await__"):  # async fakes / variants
                    _conn = await _conn
                if not _conn:
                    await asyncio.sleep(QUEUE_POLL_INTERVAL)
                    continue
            except Exception:
                pass
            tasks = work_queue.claim(worker_id="worker1", limit=QUEUE_MAX_PARALLEL)
            if not tasks:
                await asyncio.sleep(QUEUE_POLL_INTERVAL)
                continue

            async def _proc(t):
                # Pick the client that actually saw the message: the primary
                # client for the primary account, or that account's own client.
                if account_manager is not None:
                    try:
                        c = account_manager.client_for(t.get("account_id"))
                    except RuntimeError as e:
                        # Account not connected: don't silently drop — mark the
                        # task failed (retryable) so it is not lost.
                        work_queue.fail(t["id"], error=str(e), permanent=False)
                        log.warning("task %s deferred: %s", t.get("id"), e)
                        return
                else:
                    c = client
                if c is None:
                    # 3.15.4 BUGFIX: at startup the worker can claim tasks
                    # BEFORE the primary client exists (client_for returns
                    # _primary_client which is None until connected). The old
                    # path passed None into process(), _fetch failed and the
                    # task was dead-lettered with the WRONG reason
                    # ("message not found") — a startup race that permanently
                    # lost real videos. A not-ready client is TRANSIENT: fail
                    # retryably so the task survives until the next poll.
                    work_queue.fail(t["id"], error="client not ready yet",
                                    permanent=False)
                    log.warning("task %s deferred: client not ready", t.get("id"))
                    return
                await _tg_processor.process(c, work_queue, t)

            await asyncio.gather(*[_proc(t) for t in tasks])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("queue worker iteration error")
            await asyncio.sleep(QUEUE_POLL_INTERVAL)


async def main() -> None:
    # 3.10.1 closeout (reliability): the initial Telegram connect no longer
    # blocks the whole product. It runs in its own task; after
    # TG_CONNECT_TIMEOUT the API starts in DEGRADED mode (telegram_connected
    # = false, queue worker gated off) and Telegram is kept reconnecting in
    # the background until it is back. Session-level failures stay fatal as
    # before (unauthorized session, permanent connect failure, runtime
    # disconnect) and exit for a fresh systemd start.
    log.info("Connecting Telethon through local Flowseal MTProto proxy...")
    connect_task = asyncio.create_task(client.connect(), name="tg-video-connect")
    try:
        await asyncio.wait_for(asyncio.shield(connect_task),
                               timeout=TG_CONNECT_TIMEOUT)
    except TimeoutError:
        log.warning("initial Telegram connect timed out after %ss — starting in "
                    "degraded mode (API up, delivery paused, auto-reconnect)",
                    TG_CONNECT_TIMEOUT)
        event_log.record(Ev.TELEGRAM_ERROR, detail=(
            f"startup: connect timeout after {TG_CONNECT_TIMEOUT:.0f}s; degraded mode"))
    except Exception as e:
        log.warning("initial Telegram connect failed (%s: %s) — starting in "
                    "degraded mode (auto-reconnect)", type(e).__name__, e)
        event_log.record(Ev.TELEGRAM_ERROR, detail=(
            f"startup: connect failed: {type(e).__name__}; degraded mode"))

    recovered = work_queue.recover()
    event_log.record(Ev.QUEUE_RECOVERED,
                  detail=f"processing={recovered['processing']} retry={recovered['retry_wait']}")
    event_log.record(Ev.SVC_START, detail=f"pid={os.getpid()}")

    async def _telegram_lifecycle() -> None:
        nonlocal connect_task
        # (1) initial connect — Telethon retries internally per attempt, so it
        #     may take long in a degraded network; the API is already serving
        #     by then. If an attempt itself fails, retry the whole connect
        #     (never exit: a degraded route is not a session failure).
        while True:
            try:
                await connect_task
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # Session-level failures (invalid/revoked session) are fatal —
                # they will never self-heal and need an operator re-login;
                # exiting gives systemd a clean restart + a visible failure.
                if isinstance(e, (_tel_errors.AuthKeyError,
                                  _tel_errors.UnauthorizedError,
                                  _tel_errors.SessionPasswordNeededError)):
                    log.error("Telegram session invalid (%s: %s) — exiting for "
                              "manual re-login (login_qr.py)", type(e).__name__, e)
                    raise
                log.warning("Telegram connect attempt failed (%s: %s) — "
                            "retrying in %ss",
                            type(e).__name__, e, TG_RECONNECT_DELAY)
                await asyncio.sleep(TG_RECONNECT_DELAY)
                connect_task = asyncio.create_task(client.connect(),
                                                    name="tg-video-connect")
        if not await client.is_user_authorized():
            await client.disconnect()
            raise RuntimeError(
                "Telegram session not authorized; run 'python login_qr.py' once.")
        me = await client.get_me()
        log.info("Telegram user session authorized (user_id=%s)", me.id)
        event_log.record(Ev.TELEGRAM_CONNECTED, detail=f"user_id={me.id}")
        # Multi-account runtime: register the main client as the primary
        # account's live client, then connect any additional active accounts.
        # Failures on a secondary account are isolated (recorded as 'error')
        # and never stop the primary pipeline.
        account_manager.set_primary_client(client)
        try:
            await account_manager.start_all()
        except Exception:
            log.exception("secondary account startup failed (primary continues)")
        # (2) live updates until disconnect.
        await client.run_until_disconnected()

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="info", access_log=False))
    server_task = asyncio.create_task(server.serve(), name="tg-video-api")
    telegram_task = asyncio.create_task(_telegram_lifecycle(),
                                        name="tg-video-telegram")
    worker_task = asyncio.create_task(queue_worker(), name="tg-video-worker")
    # 3.27.0: gentle background frame backfill (never blocks delivery).
    frame_task = None
    if FRAME_BACKFILL:
        from app.core import frame_backfill
        frame_task = asyncio.create_task(
            frame_backfill.backfill_loop(
                client, db_conn, FRAME_DIR, interval=FRAME_BACKFILL_INTERVAL,
                batch=FRAME_BACKFILL_BATCH,
                concurrency=FRAME_BACKFILL_CONCURRENCY),
            name="tg-video-frame-backfill")
    # 3.27.5/3.27.6: background gap catch-up — replay anything the sources
    # posted while we were down AND re-check periodically while we stay up
    # (degraded-mode windows). Never blocks startup.
    catchup_task = None
    if CATCHUP:
        from app.core import catchup as _cu_mod
        catchup_task = asyncio.create_task(
            _cu_mod.catchup_loop(client, db_conn, _catchup_handle,
                                 interval=CATCHUP_INTERVAL,
                                 max_scan=CATCHUP_MAX_SCAN,
                                 skip_chats=(TARGET_CHAT,)),
            name="tg-video-catchup")
    monitor_task = None
    if NOTIFY_ENABLED:
        from app.core.notify import monitor_loop
        monitor_task = asyncio.create_task(
            monitor_loop(events=event_log, queue=work_queue, client=client,
                         owner_id=OWNER_ID, interval=NOTIFY_INTERVAL,
                         database=db, pause_store=pause_store, source_cache=cache),
            name="tg-video-monitor")
    # 3.9.0 / FR-10 §5: embedded Mini App launcher bot (opt-in, off by default).
    # tg-video runs its OWN Bot API long-poller (no Telethon user session, so it
    # never conflicts with the reader clients). /start -> Mini App button; the
    # Mini App's auth gate enforces the password. Requires MINI_APP_URL.
    miniapp_task = None
    if BOT_RUN:
        if not MINI_APP_URL:
            log.error("BOT_RUN=1 but MINI_APP_URL is empty; launcher bot not started")
        else:
            from app.core import miniapp_bot
            _launcher = miniapp_bot.MiniAppBot(token=_bot, mini_app_url=MINI_APP_URL,
                                               access=access, lock=db_lock)
            miniapp_bot.set_bot(_launcher)
            miniapp_task = asyncio.create_task(_launcher.run(),
                                               name="tg-video-miniapp-bot")
    # Explicit SIGTERM/SIGINT handling (production reliability): systemd sends
    # SIGTERM on stop/restart. Without an in-process handler, uvicorn may exit
    # on its own without ever running the finally block below -- so pending
    # albums would not be flushed, secondary account clients would not be
    # closed cleanly and the SVC_STOP event would be lost. Resolving stop_task
    # makes asyncio.wait return so the full graceful-shutdown finally block runs.
    # On Windows add_signal_handler is unavailable (NotImplementedError) -- the
    # fake-client disconnect path (tests) still covers it there.
    loop = asyncio.get_running_loop()
    stop_task = loop.create_future()

    def _on_signal(sig):
        log.info("tg-video: received %s, stopping cleanly", sig)
        server.should_exit = True
        if not stop_task.done():
            stop_task.set_result(None)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            # Pass the signal as an argument: asyncio invokes the callback with
            # (sig,), so _on_signal must receive it. Registering it without the
            # arg made the handler raise "missing 1 required positional argument:
            # 'sig'" on every SIGTERM, skipping the graceful-shutdown intent.
            # Pass the signal as an argument: asyncio invokes the callback with
            # (sig,), so _on_signal must receive it. Registering it without the
            # arg made the handler raise "missing 1 required positional argument:
            # 'sig'" on every SIGTERM, skipping the graceful-shutdown intent.
            loop.add_signal_handler(sig, _on_signal, sig)
        except (NotImplementedError, ValueError):
            pass

    try:
        done, _pending = await asyncio.wait(
            {server_task, telegram_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED)
        signalled = stop_task in done
        if signalled:
            # Clean, signal-driven stop: tear down the long-running tasks so the
            # finally block can gather them and finish the graceful shutdown.
            server.should_exit = True
            for t in (telegram_task, worker_task, monitor_task):
                if t is not None and not t.done():
                    t.cancel()
        else:
            for task in done:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await task
            if telegram_task in done and not server_task.done():
                raise RuntimeError("Telethon disconnected unexpectedly")
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, ValueError):
                pass
        # Capture any album still settling before we go down (so a pending
        # group is not silently lost on restart).
        try:
            post_capture.flush_all()
        except Exception:
            log.exception("flushing pending albums at shutdown failed")
        server.should_exit = True
        for task in (server_task, telegram_task, worker_task, monitor_task, connect_task):
            if task is not None and not task.done():
                task.cancel()
        if frame_task is not None and not frame_task.done():
            frame_task.cancel()
            await asyncio.gather(frame_task, return_exceptions=True)
        if catchup_task is not None and not catchup_task.done():
            catchup_task.cancel()
            await asyncio.gather(catchup_task, return_exceptions=True)
        await asyncio.gather(server_task, telegram_task, worker_task, connect_task,
                             return_exceptions=True)
        if monitor_task is not None:
            await asyncio.gather(monitor_task, return_exceptions=True)
        # 3.9.0 / FR-10 §5: stop the launcher bot cleanly (signal + cancel the
        # task) so its long-poll exits without leaking the connection.
        try:
            from app.core import miniapp_bot
            miniapp_bot.stop_bot()
        except Exception:
            pass
        if miniapp_task is not None and not miniapp_task.done():
            miniapp_task.cancel()
        if miniapp_task is not None:
            await asyncio.gather(miniapp_task, return_exceptions=True)
        # Cleanly close every account's client (secondary accounts included),
        # not just the primary one.
        try:
            await account_manager.stop_all()
        except Exception:
            log.exception("stopping secondary account clients failed")
        if client.is_connected():
            await client.disconnect()
        log.info("tg-video: graceful shutdown complete")
        event_log.record(Ev.SVC_STOP, detail="graceful")


if __name__ == "__main__":
    asyncio.run(main())
