"""Operational API endpoints: event history, queue, pause, rules, monitoring,
settings, import/export, quick-add, backup info and admin audit."""
import asyncio
import functools
import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path

from fastapi import Body, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core import importexport
from app.core import rules as rulesmod

try:  # 3.14.3 fail-closed password policy (defined even if argon2 missing)
    from app.core.password_auth import PasswordHashingUnavailable
except Exception:  # pragma: no cover -- defensive; module is stdlib-only
    class PasswordHashingUnavailable(RuntimeError):  # type: ignore
        pass

log = logging.getLogger(__name__)


class TimedStreamingResponse(StreamingResponse):
    """StreamingResponse + `asgi_send` stage instrumentation (3.14.3).

    Wraps the ASGI ``send`` callable and records, once per response, the
    moment the first NON-EMPTY ``http.response.body`` message is handed to
    the real send -- the actual first byte leaving the app toward the
    client. Distinct from `first_yield` (generator hand-off to this
    response) and from `first_telegram_chunk` (Telethon round-trip done).

    A plain StreamingResponse subclass: response semantics (status, headers,
    ranges, disconnect handling) are exactly Starlette's; only ``send`` is
    observed.
    """

    def __init__(self, content, *, stages=None, t_route=None, sem_ms=0.0,
                 log_ctx="", **kwargs):
        super().__init__(content, **kwargs)
        self._stages = stages
        self._t_route = t_route
        self._sem_ms = sem_ms
        self._log_ctx = log_ctx

    async def __call__(self, scope, receive, send):
        st, t_route = self._stages, self._t_route
        if st is not None and t_route is not None and "asgi_send" not in st:
            real_send = send

            async def _send(message):
                if ("asgi_send" not in st
                        and message.get("type") == "http.response.body"
                        and message.get("body")):
                    st["asgi_send"] = (time.perf_counter() - t_route) * 1000
                    if self._log_ctx:
                        log.info(
                            "media STREAM first byte %s after %.0fms stages=%s",
                            self._log_ctx, st["asgi_send"] - self._sem_ms,
                            _fmt_stages(st))
                await real_send(message)

            send = _send
        await super().__call__(scope, receive, send)


# Background single-video frame tasks (post_id -> Task), 2026-12-11.
_frame_tasks: "dict[int, asyncio.Task]" = {}
# 3.18.0 (owner: «ссылка на пост не открывается во время и некоторое время
# после создания кадра»): a background frame download eats the single
# MTProxy channel for MINUTES on big videos, starving every other Telegram
# call (post resolution, taps, previews). Auto frame generation is now
# capped at ONE concurrent download so the app stays responsive; manual
# «Новый кадр» keeps its own bound (_regen_sem).
_AUTO_FRAME_DL = asyncio.Semaphore(1)


def _sniff_media_type(path) -> "str | None":
    """Content type from the file's magic bytes (2026-12-11). Telegram
    'animations' are H.264 MP4 (the old map claimed image/png) and documents
    are arbitrary -- sniffing keeps Content-Type honest for <video>/<img> and
    for browsers deciding how to play a streamed file."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return None
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[4:8] == b"ftyp":
        return "video/mp4"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "video/webm"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:4] == b"%PDF":
        return "application/pdf"
    return None


def _fallback_media_type(media_type: str) -> str:
    """Map-only content type when magic bytes are inconclusive."""
    if media_type in ("video", "video_note", "animation"):
        # Animations are H.264 MP4 on Telegram -- never image/png (old bug).
        return "video/mp4"
    if media_type == "photo":
        return "image/jpeg"
    return "application/octet-stream"


# 3.12.0: content type for streamed Telegram files, by stored file name
# extension (Telegram file names carry the real container). Falls back to the
# media-type map when the extension is unknown/absent.
_EXT_MIME = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo",
    ".gif": "image/gif", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png", ".webp": "image/webp",
    ".pdf": "application/pdf", ".zip": "application/zip",
    ".doc": "application/msword",
    ".docx": ("application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document"),
    ".mp3": "audio/mpeg", ".oga": "audio/ogg", ".wav": "audio/wav",
}


def _mime_for(item: dict) -> str:
    import os
    name = str(item.get("file_name") or "")
    ext = os.path.splitext(name)[1].lower()
    if ext in _EXT_MIME:
        return _EXT_MIME[ext]
    return _fallback_media_type(str(item.get("media_type") or ""))


def _worker_health(queue) -> dict:
    """Worker/pipeline liveness (§7.3): a live process can still have a wedged
    worker. `stale_inflight` counts in-flight tasks past their lease (no progress);
    if > 0 the UI/alert flags a stall instead of a green "everything is fine".
    `hasattr` keeps this safe if a fake queue without the method is injected."""
    if hasattr(queue, "stale_inflight"):
        stale = queue.stale_inflight()
    else:
        stale = {"processing": 0, "sending": 0, "total": 0}
    return {"stale_inflight": stale, "making_progress": stale["total"] == 0}


def _parse_uid(x_init_data: str) -> int:
    """Extract the Telegram user id from WebApp initData. `auth.verify` has
    already validated the signature, so this is only used to route the
    password-access gate."""
    import json
    from urllib.parse import parse_qsl
    pairs = dict(parse_qsl(x_init_data, keep_blank_values=True, strict_parsing=True))
    return int(json.loads(pairs["user"])["id"])


def _parse_user(x_init_data: str) -> dict:
    """The full validated user payload from initData (id, username, first_name,
    last_name, ...). Display fields are best-effort -- a username may be absent
    or change later; only the id is a reliable identifier. Returns {} if the
    initData has no user payload (auth.verify would already have rejected it)."""
    import json
    from urllib.parse import parse_qsl
    try:
        pairs = dict(parse_qsl(x_init_data, keep_blank_values=True, strict_parsing=True))
        return json.loads(pairs["user"])
    except (KeyError, ValueError, IndexError):
        return {}


def _media_headers() -> dict:
    """Headers for private media (3.7.5 §6): the media must never land in a
    shared/public browser cache, and must not leak the referring URL. The
    frontend loads it via an authorized fetch into a per-document Blob URL, so
    'private, no-store' is safe and keeps the asset out of any cache keyed by
    URL (a stolen/known URL stays useless)."""
    return {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


def _thumb_headers() -> dict:
    """Headers for card thumbnails (3.11.0): small, content-addressed JPEGs
    fetched via authorized JS. Short private cache is safe -- the URL alone is
    useless without initData, and re-fetching a 20 KB thumb is cheap."""
    return {"Cache-Control": "private, max-age=3600",
            "Referrer-Policy": "no-referrer"}


# -- 3.14.0: bounded concurrent Telegram streams -------------------------------
# Each true-stream response holds ONE Telethon GetFile transfer (and a DC
# sender) for its whole lifetime. Without a cap, a handful of simultaneous
# viewers could exhaust the MTProxy connection pool and starve the rest of
# the app (capture, queue). The cap is generous for a single-owner Mini App;
# beyond it a request waits briefly for a free slot and then gets an honest
# 503 the player can retry.
STREAM_MAX_CONCURRENT = int(os.environ.get("MEDIA_STREAM_MAX", "6"))
STREAM_ACQUIRE_TIMEOUT_S = 45
_stream_sem: asyncio.Semaphore | None = None


def _fmt_stages(stages: dict) -> str:
    """3.14.2: compact "k=+ms" stage timeline (numeric only, no
    secrets, no ids beyond what the caller already logs)."""
    return " ".join(f"{k}=+{v:.0f}"
                    for k, v in sorted(stages.items()))


def _get_stream_sem() -> asyncio.Semaphore:
    global _stream_sem
    if _stream_sem is None:
        _stream_sem = asyncio.Semaphore(max(1, STREAM_MAX_CONCURRENT))
    return _stream_sem


def _safe_pool_frame(frame_dir, post_id: int, name: str,
                    *, pool_only: bool = False) -> "Path | None":
    """3.18.0: a frame file of THIS post only — the name must be exactly
    `frame-<post_id>.jpg` (the current/auto frame) or `frame-<post_id>-p<k>.jpg`
    (a pool slot), and the file must exist inside frame_dir. `pool_only`
    (delete) rejects the auto frame. Traversal, other posts and foreign names
    are rejected, so select/delete can never touch foreign files."""
    import re
    pat = (rf"frame-{post_id}-p\d+\.jpg" if pool_only
           else rf"frame-{post_id}(?:-p\d+)?\.jpg")
    if not name or not re.fullmatch(pat, name):
        return None
    fp = _safe_under(Path(frame_dir), Path(frame_dir) / name)
    return fp


def _safe_under(base: "Path", candidate: "Path") -> "Path | None":
    """Return `candidate` only if it resolves to a real file strictly inside
    `base`. Guards the public frame/media endpoints against `../` traversal
    and symlink escapes (all file serving must stay within its directory).
    Returns None when the path is not a contained, existing file."""
    try:
        base_r = Path(base).resolve()
        cand_r = Path(candidate).resolve()
    except (OSError, ValueError):
        return None
    if not cand_r.is_file():
        return None
    if base_r not in cand_r.parents:
        return None
    return cand_r


def _frame_pair_candidates(conn, limit: int, exclude=()) -> list[dict]:
    """3.27.21 — queue rows WE delivered as a self-made «frame + video»
    pair: a two-element ``delivered_msg_ids`` array with ``grouped_id``
    NULL (a source album never has grouped_id NULL on its elements).

    ``exclude`` holds queue ids already rebuilt — without it a successfully
    rebuilt row (now a fresh two-element group again) would match forever
    and be torn down in an endless loop."""
    excl = {int(i) for i in exclude}
    rows = conn.execute(
        "SELECT id, source_id, tg_msg_id, delivered_msg_ids FROM queue"
        " WHERE delivered_msg_ids LIKE '[%,%' AND grouped_id IS NULL"
        "   AND status = 'succeeded'"
        " ORDER BY id").fetchall()
    out = []
    for r in rows:
        if r["id"] in excl:
            continue
        try:
            ids = [int(i) for i in json.loads(r["delivered_msg_ids"])]
        except (ValueError, TypeError):
            continue
        if len(ids) == 2:
            out.append({"queue_id": r["id"], "source_id": r["source_id"],
                        "tg_msg_id": r["tg_msg_id"], "ids": ids})
        if len(out) >= limit:
            break
    return out


async def _rebuild_one_pair(client, pair: dict, target_chat):
    """3.27.21 — verify + delete one old «frame + video» group. Returns
    ("deleted", "") on success or ("skip_*"/"failed", why). Raises on
    transport errors (FloodWaitError is handled by the caller)."""
    frame_id, video_id = pair["ids"]
    msgs = await client.get_messages(target_chat, ids=[frame_id, video_id])
    by_id = {m.id: m for m in (msgs or []) if m is not None}
    if len(by_id) < 2:
        return "skip_missing", f"forum messages gone: {sorted(by_id)}"
    v = by_id[video_id]
    if not (getattr(v, "video", None) or getattr(v, "document", None)
            or getattr(v, "animation", None)):
        return "skip_not_video", f"msg {video_id} is not a video"
    src = await client.get_messages(pair["source_id"],
                                    ids=[pair["tg_msg_id"]])
    if not src or src[0] is None:
        return "skip_source_gone", "source message no longer exists"
    await client.delete_messages(target_chat, [frame_id, video_id])
    return "deleted", ""


_REBUILD_META_KEY = "rebuild.frame_pairs.done"


def _rebuilt_ids(database) -> set[int]:
    """3.27.21 — queue ids already torn down + requeued by the rebuild
    (persisted so a restarted/re-run batch never re-deletes fresh pairs)."""
    raw = ""
    try:
        raw = database.get_setting(_REBUILD_META_KEY) or ""
    except Exception:
        return set()
    out = set()
    for part in raw.replace(",", " ").split():
        try:
            out.add(int(part))
        except ValueError:
            continue
    return out


def _save_rebuilt_ids(database, ids) -> None:
    try:
        database.set_setting(_REBUILD_META_KEY,
                             ",".join(str(int(i)) for i in sorted(ids)))
    except Exception:
        pass


def register_ops(app, *, database, auth, tg_client, events=None, queue=None,
                 pause_store=None, rule_resolver=None, db_lock=None,
                 source_cache=None, refresher=None,
                 post_store=None, access=None, account_store=None,
                 account_manager=None,
                 frame_dir=None, auth_required=False, target_chat=None,
                 media_ticket_key=None, intake_store=None, intake_readd=None,
                 catchup_handle=None):
    """Register management routes on an existing FastAPI app."""

    def auth_dep(x_init_data: str = Header(default="", alias="X-Init-Data")):
        auth.verify(x_init_data)
        # When password auth is enforced, the WebApp signature alone is not
        # enough: the Telegram user must also hold a valid, non-expired, non
        # locked access grant. This is what stops direct API access bypass.
        if auth_required and access is not None:
            uid = _parse_uid(x_init_data)
            if not access.is_access_granted(uid):
                raise HTTPException(status_code=403, detail="access expired or not granted")

    # -- media streaming tickets (2026-12-11) --------------------------------
    # A native <video src> cannot send the X-Init-Data header, so the media
    # route also accepts a short-lived ticket bound to one (post, pos) with an
    # expiry. Tickets are issued ONLY to fully authorized callers (auth_dep on
    # the issue endpoint) and are derived from a server-side key (domain-
    # separated HMAC of the bot token -- no new secret to manage). A leaked
    # URL stops working after the TTL and unlocks nothing else.
    # MEDIA_TICKET_TTL is an env knob (default 900 s) so browser E2E trials
    # can exercise the REAL expired-ticket 403 path with a short TTL.
    _TICKET_TTL = int(os.environ.get("MEDIA_TICKET_TTL") or 900)

    def _ticket_sig(post_id: int, pos: int, exp: int) -> "str | None":
        if media_ticket_key is None:
            return None
        msg = f"tg-video-media-ticket-v1:{post_id}:{pos}:{exp}".encode()
        return hmac.new(media_ticket_key, msg, hashlib.sha256).hexdigest()[:32]

    def _ticket_ok(post_id: int, pos: int, exp: int, ticket: str) -> bool:
        if media_ticket_key is None or not ticket or exp <= 0:
            return False
        if exp < time.time():
            return False
        want = _ticket_sig(post_id, pos, exp)
        return bool(want) and hmac.compare_digest(want, ticket)

    # -- background frame generation (2026-12-11, 3.12.0) ------------------
    # The first access to a single video's bytes also produces its card frame
    # asynchronously, so the list shows a real preview on subsequent loads.
    # 3.12.0: media are streamed (no local full file on the request path), so
    # the generator fetches the full file ITSELF through the same bounded
    # media-cache (LRU) when no path is passed. Best-effort: missing ffmpeg or
    # a corrupt file only logs a warning (the video itself is already served).
    def _schedule_frame_generation(post_id: int, video_path=None, client=None) -> None:
        if post_store is None or frame_dir is None:
            return
        existing = _frame_tasks.get(post_id)
        if existing is not None and not existing.done():
            return

        async def _gen() -> None:
            try:
                from app.core import frames, media_cache
                path = video_path
                if path is None:
                    p = post_store.get(post_id)
                    if p is None or not p.items:
                        return
                    it0 = p.items[0]
                    if not it0.get("file_id"):
                        return
                    # T5.2: download through the account that can see the
                    # source (post.account_id -> source_accounts -> primary),
                    # never blindly the primary.
                    _c = client
                    if _c is None:
                        _cand = getattr(p, "account_id", None) or 1
                        if _cand != 1 and account_manager is not None and account_store is not None:
                            try:
                                if account_store.get(_cand) is not None:
                                    _c = account_manager.client_for(_cand)
                                else:
                                    _c = tg_client
                            except Exception:
                                _c = tg_client
                        elif _cand == 1:
                            _c = tg_client
                    # 3.16.1 (owner: «найди способ сделать кадр без загрузки
                    # видео вообще, даже в первый раз»): Telegram's servers
                    # attach a small preview thumbnail to video messages
                    # (document.thumbs — a few-KB JPEG of the opening moment,
                    # often embedded in the message object itself). Fetch it
                    # FIRST: the first frame becomes instant with ZERO video
                    # download. No preview -> the existing download path.
                    try:
                        _msgs = await _c.get_messages(
                            p.origin_chat,
                            ids=[it0.get("origin_msg_id") or p.origin_msg_id])
                        _m = (_msgs[0] if _msgs else None) if isinstance(
                            _msgs, (list, tuple)) else _msgs
                        if _m is not None:
                            _dest = Path(frame_dir) / f"frame-{post_id}.jpg"
                            if await media_cache.try_preview_thumb(
                                    _c, _m, _dest):
                                post_store.set_frame(
                                    post_id, str(_dest), source="auto")
                                log.info("frame post=%s: server preview "
                                         "thumbnail (zero video download)",
                                         post_id)
                                return
                    except Exception as e:
                        log.warning("preview thumb post=%s: %s: %s",
                                    post_id, type(e).__name__, e)
                    async with _AUTO_FRAME_DL:
                        path = await media_cache.get_or_download(
                            _c, it0["file_id"],
                            Path(frame_dir).parent / "media-cache",
                            key=f"{post_id}-1", media_type=it0["media_type"],
                            origin_chat=p.origin_chat,
                            origin_msg_id=it0.get("origin_msg_id") or p.origin_msg_id)
                    if path is None:
                        log.warning("frame: post %s media not downloadable",
                                    post_id)
                        return
                res = await asyncio.to_thread(frames.regenerate_frame,
                                              str(path),
                                              out_dir=str(frame_dir),
                                              post_id=post_id)
                post_store.set_frame(post_id, str(res.path), source="auto")
                log.info("frame generated for post %s at %.1fs",
                         post_id, res.at_seconds)
                # 3.16.0: the video file is right here — extract the frame
                # POOL from this ONE download (best effort) so every later
                # «Новый кадр» is an offline switch, never another MTProxy
                # download (owner: «не засорять сервер постоянной загрузкой
                # всех видео» + «регенерация должна быть мгновенной»).
                try:
                    await asyncio.to_thread(
                        frames.extract_pool, str(path),
                        out_dir=str(frame_dir), post_id=post_id)
                except Exception as e:
                    log.warning("frame pool post=%s: %s", post_id, e)
            except Exception as e:
                log.warning("frame generation failed post=%s: %s", post_id, e)

        _frame_tasks[post_id] = asyncio.create_task(_gen())

    def locked(fn):
        # functools.wraps keeps fn's real signature so FastAPI still resolves
        # the route's typed parameters (body/header) through the wrapper.
        @functools.wraps(fn)
        def _w(*a, **k):
            if db_lock is not None:
                with db_lock:
                    return fn(*a, **k)
            return fn(*a, **k)
        return _w

    def _require_owner(x_init_data: str) -> int:
        """Owner gate for admin endpoints (allow-list user management).

        The caller must present a valid WebApp initData whose user.id ==
        OWNER_ID. Validity (signature + freshness) is enforced by auth.verify
        (which raises otherwise); the owner identity is checked against
        auth.owner_id. This is identity-gated (like set-password), NOT behind
        the access grant, so the owner can manage users even while their own
        grant is locked/expired. Raises 403 for anyone but the owner.
        """
        auth.verify(x_init_data)
        uid = _parse_uid(x_init_data)
        if not auth.owner_id or uid != auth.owner_id:
            raise HTTPException(status_code=403, detail="owner only")
        return uid

    # -- event history ----------------------------------------------------
    @app.get("/api/events", dependencies=[Depends(auth_dep)])
    def list_events(etype: str | None = None, source_id: int | None = None,
                    status: str | None = None, q: str | None = None,
                    since: float | None = None, until: float | None = None,
                    limit: int = Query(50, ge=1, le=500),
                    offset: int = Query(0, ge=0)):
        items = events.query(etype=etype, source_id=source_id, status=status,
                             q=q, since=since, until=until, limit=limit,
                             offset=offset)
        total = events.count(etype=etype, source_id=source_id, status=status,
                             since=since, until=until)
        # 3.10.1 FR-01: history rows link to the post they describe. Events
        # carry queue_task_id; join the queue row (once, batched) to surface
        # its post_id so the UI can offer "Открыть пост" without a schema change.
        task_ids = {it.get("queue_task_id") for it in items
                    if it.get("queue_task_id")}
        if task_ids and database is not None:
            qm = ",".join("?" * len(task_ids))
            qrows = database.conn.execute(
                f"SELECT id, post_id, source_id, tg_msg_id FROM queue "
                f"WHERE id IN ({qm})", tuple(task_ids)).fetchall()
            pmap = {r["id"]: r["post_id"] for r in qrows}
            # 3.13.0 FR-01/FR-02: queue.post_id is historically NULL — resolve
            # the missing ones through the post's origin coordinates.
            if post_store is not None:
                for r in qrows:
                    if r["post_id"] is not None:
                        continue
                    p = post_store.get_by_origin(int(r["source_id"]),
                                                 int(r["tg_msg_id"]))
                    if p is not None:
                        pmap[r["id"]] = p.id
            for it in items:
                tid = it.get("queue_task_id")
                if tid in pmap:
                    it["post_id"] = pmap[tid]
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.get("/api/events/stats", dependencies=[Depends(auth_dep)])
    def event_stats():
        since24 = time.time() - 86400
        return {
            "types": events.distinct_types(),
            "last24h": events.count(since=since24),
            "errors24h": events.count(since=since24, status="error"),
            "source_events": events.count(),
        }

    @app.get("/api/events/types", dependencies=[Depends(auth_dep)])
    def event_types():
        return {"types": events.distinct_types()}

    # -- processing queue -------------------------------------------------
    @app.get("/api/queue", dependencies=[Depends(auth_dep)])
    def queue_view(status: str | None = None, limit: int = Query(50, ge=1, le=500),
                   offset: int = Query(0, ge=0)):
        items = queue.list(status=status, limit=limit, offset=offset)
        # 3.13.0 FR-01/FR-02: "Открыть пост" from queue rows. queue.post_id was
        # never populated by enqueue(), so resolve the post through its origin
        # coordinates — works for existing rows without a backfill migration.
        if post_store is not None:
            for it in items:
                if it.get("post_id") is None:
                    try:
                        p = post_store.get_by_origin(
                            int(it["source_id"]), int(it["tg_msg_id"]))
                    except (KeyError, TypeError, ValueError):
                        p = None
                    it["post_id"] = p.id if p is not None else None
        # 3.13.0 T9.3: the destination TOPIC of a row (routing_mode=topics):
        # the name + id let the queue UI say WHERE a task is going and click
        # through to the Topics tab. queue.topic_id stores the FORUM topic id
        # (topics.topic_id); the row's `destination` is the chat id.
        topic_names = {}
        try:
            for t in database.list_topics():
                if t.chat_id is not None and t.topic_id is not None:
                    topic_names[(t.chat_id, t.topic_id)] = t
        except Exception:
            topic_names = {}
        for it in items:
            t = topic_names.get((it.get("destination"), it.get("topic_id")))
            it["dest_topic_name"] = t.name if t else None
            it["dest_topic_id"] = t.id if t else None
        # 3.15.3: honest hyperlinks per row — the ORIGINAL message in the
        # source (username, or the member-only t.me/c/ form for private
        # supergroups) and the PUBLISHED message when delivery succeeded.
        from app.core import links as _qlinks
        _smeta: dict = {}
        for it in items:
            sid = it.get("source_id")
            if sid is not None:
                if sid not in _smeta:
                    _smeta[sid] = _source_meta(database, sid, source_cache)
                it["src_link"] = _qlinks.message_link(
                    chat_id=sid, msg_id=int(it["tg_msg_id"]),
                    username=_smeta[sid].get("username"),
                    source_id=sid).to_dict()
            if it.get("status") == "succeeded" and it.get("delivered_msg_id"):
                it["dest_link"] = _qlinks.message_link(
                    chat_id=it.get("destination") or target_chat,
                    msg_id=int(it["delivered_msg_id"])).to_dict()
        try:
            _tp = queue.throughput()
        except Exception:
            _tp = None
        return {"items": items, "counts": queue.counts(),
                "paused": queue.is_paused(), "throughput": _tp}

    @app.post("/api/queue/pause", dependencies=[Depends(auth_dep)])
    def queue_pause():
        queue.set_paused(True)
        if events is not None:
            events.record("queue.paused")
        database.audit("queue.pause")
        return {"ok": True, "paused": True}

    @app.post("/api/queue/resume", dependencies=[Depends(auth_dep)])
    def queue_resume():
        queue.set_paused(False)
        if events is not None:
            events.record("queue.resumed")
        database.audit("queue.resume")
        return {"ok": True, "paused": False}

    class RetryIn(BaseModel):
        task_ids: list[int] | None = None

    @app.post("/api/queue/retry", dependencies=[Depends(auth_dep)])
    def queue_retry(r: RetryIn = Body(...)):
        if r.task_ids:
            # 3.13.0 T2.2: per-task verdicts — refused tasks are reported,
            # never silently skipped or blindly reset.
            res = queue.retry_many(r.task_ids)
            return {"ok": True, "retried": len(res["applied"]),
                    "rejected": res["rejected"]}
        n = queue.retry_all()
        return {"ok": True, "retried": n}

    @app.post("/api/queue/{task_id}/retry", dependencies=[Depends(auth_dep)])
    def queue_retry_one(task_id: int):
        # 3.13.0 T2.2: guard — an active/unknown/succeeded task is refused
        # with an actionable reason (409), not blindly reset.
        refusal = queue.retry_refusal(task_id)
        if refusal is not None:
            code = 404 if refusal == "task not found" else 409
            raise HTTPException(status_code=code, detail=refusal)
        if not queue.retry(task_id):
            raise HTTPException(status_code=404,
                                detail="task not found or status changed")
        return {"ok": True, "task_id": task_id}

    @app.post("/api/queue/{task_id}/cancel", dependencies=[Depends(auth_dep)])
    def queue_cancel_one(task_id: int):
        ok = queue.cancel(task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="task not cancellable")
        return {"ok": True}

    class CaptionRepairIn(BaseModel):
        since_ts: float = 0.0
        limit: int = 400
        force: bool = False      # 3.27.0: re-apply the CURRENT template to
                                 # EVERY delivered post (owner: «поменяй
                                 # описание на то которое я поставил» — all
                                 # topics, not only the broken window)
        after_id: int = 0        # pagination cursor for the force sweep

    @app.post("/api/queue/repair-captions", dependencies=[Depends(auth_dep)])
    async def queue_repair_captions(r: CaptionRepairIn = Body(...)):
        """3.26.2: repair the brief window where 3.26.0 forwards logged
        dest_msg=None — the delivered copies kept the ORIGINAL caption
        instead of the rendered template. A forwarded message keeps the
        ORIGINAL message date, so each affected task matches its delivered
        copy by (post ts) within a few seconds; then the template caption is
        applied with one edit and the delivered id is recorded."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        if r.force:
            # 3.27.0 force sweep: every succeeded task past the cursor — the
            # delivered id is ALREADY recorded (delivered_msg_id / the JSON
            # list), so no date matching is needed; one edit per post.
            rows = queue.conn.execute(
                "SELECT id, source_id, tg_msg_id, completed_at, "
                "delivered_msg_id, delivered_msg_ids FROM queue "
                "WHERE status='succeeded' AND id > ? "
                "AND completed_at > ? AND deleted_at IS NULL "
                "ORDER BY id LIMIT ?",
                (int(r.after_id), float(r.since_ts), int(r.limit))).fetchall()
            results = []
            cursor = int(r.after_id)
            import json as _json_f
            for t in rows:
                tid = int(t["id"])
                cursor = tid
                sid = int(t["source_id"])
                mid = int(t["tg_msg_id"])
                did = t["delivered_msg_id"]
                if did is None and t["delivered_msg_ids"]:
                    try:
                        _ids = _json_f.loads(t["delivered_msg_ids"])
                        did = _ids[0] if _ids else None
                    except Exception:
                        did = None
                if did is None:
                    results.append({"task": tid, "ok": False,
                                    "why": "no delivered id recorded"})
                    continue
                p = post_store.get_by_origin(sid, mid) if post_store else None
                if p is None:
                    # 433 old prod tasks predate the posts store. The owner's
                    # ask covers ALL delivered posts in ALL topics, and the
                    # template applies on its own (static or variable-less):
                    # render it from the effective rule config with empty vars
                    # instead of giving up on the post.
                    try:
                        from app.core import rules as _rules_fb
                        _cfg = rule_resolver.effective(sid, None)
                        _cap_fb = _rules_fb.apply_caption(
                            _cfg, "", _rules_fb.caption_vars(
                                source_title="", source_username="", date="",
                                time="", original_caption="", category="",
                                source_link=""))
                    except Exception:
                        _cap_fb = ""
                    if not _cap_fb:
                        results.append({"task": tid, "ok": False,
                                        "why": "post not found, no template"})
                        continue
                    try:
                        from app.core.rich_text import to_telegram_html as _rt_html_n
                        await tg_client.edit_message(
                            target_chat, int(did),
                            text=_rt_html_n(_cap_fb) if _cap_fb else "",
                            parse_mode="HTML" if _cap_fb else None)
                    except Exception as exc:
                        if "not modified" in str(exc).lower():
                            results.append({"task": tid, "ok": True,
                                            "dest_msg": int(did),
                                            "unchanged": True})
                            continue
                        results.append({"task": tid, "ok": False,
                                        "why": f"edit failed: {str(exc)[:120]}"})
                        continue
                    results.append({"task": tid, "ok": True,
                                    "dest_msg": int(did), "no_post": True})
                    continue
                src_meta = _source_meta(database, sid, source_cache)
                rendered = _post_rendered_caption(p, src_meta, database,
                                                  rule_resolver)
                caption = rendered.text if rendered else ""
                try:
                    from app.core.rich_text import to_telegram_html as _rt_html_f
                    await tg_client.edit_message(
                        target_chat, int(did),
                        text=_rt_html_f(caption) if caption else "",
                        parse_mode="HTML" if caption else None)
                except Exception as exc:
                    # Telegram refuses a no-op edit — the caption ALREADY
                    # matches the template: that is success, not a failure.
                    if "not modified" in str(exc).lower():
                        results.append({"task": tid, "ok": True,
                                        "dest_msg": int(did),
                                        "unchanged": True})
                        continue
                    results.append({"task": tid, "ok": False,
                                    "why": f"edit failed: {str(exc)[:120]}"})
                    continue
                results.append({"task": tid, "ok": True, "dest_msg": int(did)})
            repaired = sum(1 for x in results if x["ok"])
            try:
                database.audit("queue.repair_captions",
                               detail=(f"force repaired={repaired}/"
                                       f"{len(rows)} after={cursor}"))
            except Exception:
                pass
            log.info("caption repair(force): %d/%d after=%d",
                     repaired, len(rows), cursor)
            return {"ok": True, "checked": len(rows), "repaired": repaired,
                    "after_id": cursor, "items": results[:50]}
        rows = queue.conn.execute(
            "SELECT id, source_id, tg_msg_id, completed_at FROM queue "
            "WHERE status='succeeded' AND delivered_msg_id IS NULL "
            "AND completed_at > ? AND deleted_at IS NULL ORDER BY id",
            (float(r.since_ts),)).fetchall()
        if not rows:
            return {"ok": True, "checked": 0, "repaired": 0, "items": []}
        try:
            dest = await tg_client.get_messages(target_chat,
                                                limit=int(r.limit))
        except Exception as exc:
            raise HTTPException(status_code=502,
                                detail=f"dest fetch failed: {str(exc)[:160]}")
        by_date: dict = {}
        for m in (dest or []):
            try:
                by_date.setdefault(int(m.date.timestamp()), []).append(m)
            except Exception:
                continue
        used: set = set()
        results = []
        for t in rows:
            tid = int(t["id"])
            sid = int(t["source_id"])
            mid = int(t["tg_msg_id"])
            p = post_store.get_by_origin(sid, mid) if post_store else None
            if p is None:
                results.append({"task": tid, "ok": False,
                                "why": "post not found"})
                continue
            src_meta = _source_meta(database, sid, source_cache)
            rendered = _post_rendered_caption(p, src_meta, database,
                                              rule_resolver)
            caption = rendered.text if rendered else ""
            match = None
            # 3.26.3 (prod probe: a user-account forward stamps the copy
            # with the FORWARD time, not the original message date): the
            # primary key is the task's completed_at within ±3 s; the post
            # ts is only the fallback for freshly-posted sources.
            ts_key = None
            try:
                ts_key = int(float(t["completed_at"] or 0)) or None
            except Exception:
                ts_key = None
            if not ts_key:
                try:
                    ts_key = int(getattr(p, "ts", 0) or 0) or None
                except Exception:
                    ts_key = None
            if ts_key:
                for dk in range(ts_key - 3, ts_key + 4):
                    for m in by_date.get(dk, []):
                        if id(m) not in used:
                            match = m
                            break
                    if match is not None:
                        break
            if match is None:
                results.append({"task": tid, "ok": False,
                                "why": "no delivered copy matched"})
                continue
            did = int(match.id)
            used.add(id(match))
            try:
                from app.core.rich_text import to_telegram_html as _rt_html
                await tg_client.edit_message(
                    target_chat, did,
                    text=_rt_html(caption) if caption else "",
                    parse_mode="HTML" if caption else None)
            except Exception as exc:
                results.append({"task": tid, "ok": False,
                                "why": f"edit failed: {str(exc)[:120]}"})
                continue
            try:
                import json as _json_rp
                queue.conn.execute(
                    "UPDATE queue SET delivered_msg_id=?, delivered_msg_ids=?"
                    " WHERE id=?",
                    (did, _json_rp.dumps([did]), tid))
                queue.conn.commit()
            except Exception:
                pass
            results.append({"task": tid, "ok": True, "dest_msg": did})
        repaired = sum(1 for x in results if x["ok"])
        try:
            database.audit("queue.repair_captions",
                           detail=f"repaired={repaired}/{len(rows)}")
        except Exception:
            pass
        log.info("caption repair: %d/%d", repaired, len(rows))
        return {"ok": True, "checked": len(rows), "repaired": repaired,
                "items": results[:50]}

    class CaptionChatSweepIn(BaseModel):
        max_edits: int = 120     # edit cap per call (HTTP stays fast)
        scan_limit: int = 400    # messages scanned per call
        # Telethon semantics: max_id = "only messages with id BELOW X";
        # 0 = no filter. The driver walks the history downwards.
        max_id: int = 0

    @app.post("/api/queue/repair-captions-chat", dependencies=[Depends(auth_dep)])
    async def queue_repair_captions_chat(r: CaptionChatSweepIn = Body(...)):
        """3.27.1 — CHAT-TRUTH sweep (owner: «абсолютно во всех темах, за
        всё время, включая прошлые»). The DB-driven sweeps can only edit
        copies whose delivered id was RECORDED; albums' sibling messages,
        ancient tasks and empty captions stayed original. This endpoint
        scans the destination chat itself and edits EVERY media message
        whose caption differs from the owner's configured template — the
        channel is the source of truth, not the queue bookkeeping."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        from app.core import rules as _rl_chat
        _resolver = rule_resolver
        if _resolver is None:  # test fixtures may build without one
            _resolver = _rl_chat.RuleResolver(database.conn)
        cfg = _resolver.effective(None, None)
        expected = _rl_chat.apply_caption(
            cfg, "", _rl_chat.caption_vars(
                source_title="", source_username="", date="", time="",
                original_caption="", category="", source_link=""))
        if not expected:
            raise HTTPException(
                status_code=409,
                detail="no caption template configured — nothing to apply")
        from app.core.rich_text import to_telegram_html as _rt_chat
        from app.core.topic_audit import caption_ok as _cap_ok_chat
        from app.core.topic_audit import format_ok as _fmt_ok_chat
        from app.core.topic_audit import raw_caption as _raw_chat
        html = _rt_chat(expected)
        scanned = edited = failed = ok = 0
        off_template = off_format = 0
        next_id = 0
        failures: list = []
        samples: list = []
        notmod = 0
        notmod_why: list = []
        text_empty = text_nonempty = 0
        text_samples: list = []
        try:
            async for m in tg_client.iter_messages(
                    target_chat, limit=int(r.scan_limit),
                    max_id=int(r.max_id)):
                scanned += 1
                next_id = int(m.id)
                # text-only messages are not deliveries: never touch them
                if m.media is None:
                    # 3.27.13: text-only messages used to be skipped
                    # entirely. The owner keeps reporting «посты без
                    # текста» while media posts classify clean — count
                    # empty/whitespace-only text messages so the claim
                    # can be tested against EVERY message of the chat.
                    _t, _e = _raw_chat(m)
                    if not (_t or "").strip():
                        text_empty += 1
                        if len(text_samples) < 5:
                            text_samples.append(int(m.id))
                    else:
                        text_nonempty += 1
                    continue
                # 3.27.9: classify BEFORE editing. Only a message that is
                # missing the template OR shows raw URLs/markup (broken
                # hyperlink formatting) gets an edit — a healthy caption is
                # never re-sent (mass re-edits caused account-wide
                # FloodWait in the past).
                # 3.27.10: classify on the RAW text + entities — ``.text``
                # unparses link entities back into markdown and made every
                # healthy anchored caption look broken.
                mtext, ments = _raw_chat(m)
                lab_ok = _cap_ok_chat(mtext, expected)
                fmt_ok = _fmt_ok_chat(mtext, ments)
                if lab_ok and fmt_ok:
                    ok += 1
                    continue
                if not lab_ok:
                    off_template += 1
                if not fmt_ok:
                    off_format += 1
                if len(samples) < 5:
                    samples.append({"id": int(m.id),
                                    "text": mtext[:600],
                                    "len": len(mtext),
                                    "mtext_eq_expected": mtext == expected,
                                    "html_eq_mtext": html == mtext,
                                    "html_head": html[:120],
                                    "media": type(m.media).__name__})
                if edited >= int(r.max_edits):
                    break
                try:
                    await tg_client.edit_message(
                        target_chat, int(m.id), text=html,
                        parse_mode="HTML")
                    edited += 1
                except Exception as exc:
                    if "not modified" in str(exc).lower():
                        notmod += 1
                        if len(notmod_why) < 3:
                            notmod_why.append(
                                f"{type(exc).__name__}: {str(exc)[:160]}")
                        continue
                    failed += 1
                    if len(failures) < 20:
                        failures.append({"msg": int(m.id),
                                         "why": str(exc)[:100]})
        except Exception as exc:
            raise HTTPException(status_code=502,
                                detail=f"dest scan failed: {str(exc)[:160]}")
        try:
            database.audit("queue.repair_captions_chat",
                           detail=(f"scanned={scanned} edited={edited} "
                                   f"failed={failed} ok={ok} "
                                   f"off_tpl={off_template} "
                                   f"off_fmt={off_format} next={next_id}"))
        except Exception:
            pass
        log.info("caption chat sweep: scanned=%d edited=%d failed=%d "
                 "ok=%d off_tpl=%d off_fmt=%d notmod=%d text_empty=%d "
                 "text_nonempty=%d next=%d",
                 scanned, edited, failed, ok, off_template, off_format,
                 notmod, text_empty, text_nonempty, next_id)
        return {"ok": True, "scanned": scanned, "edited": edited,
                "failed": failed, "ok_count": ok,
                "off_template": off_template,
                "off_format": off_format, "next_max_id": next_id,
                "not_modified": notmod, "samples": samples,
                "text_empty": text_empty,
                "text_nonempty": text_nonempty,
                "text_empty_ids": text_samples,
                "notmod_why": notmod_why,
                "failures": failures}

    class AuditTopicsIn(BaseModel):
        max_scan_per_topic: int = 400  # history cap per topic (HTTP stays fast)
        max_fix: int = 0               # 0 = dry run (counts only)
        max_topics: int = 0            # 0 = every topic of the forum

    @app.post("/api/queue/audit-topics", dependencies=[Depends(auth_dep)])
    async def queue_audit_topics(r: AuditTopicsIn = Body(...)):
        """3.27.4 — per-topic caption audit (owner: «зайди в каждую тему,
        посмотри каждый пост»). Walks the destination forum topic by topic
        and reports scanned/media/off-template/fixed per topic, so the 100%
        claim is proven PER TOPIC instead of one aggregate number.
        ``max_fix=0`` is a read-only dry run."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        from app.core import rules as _rl_at
        _resolver = rule_resolver
        if _resolver is None:  # test fixtures may build without one
            _resolver = _rl_at.RuleResolver(database.conn)
        cfg = _resolver.effective(None, None)
        expected = _rl_at.apply_caption(
            cfg, "", _rl_at.caption_vars(
                source_title="", source_username="", date="", time="",
                original_caption="", category="", source_link=""))
        if not expected:
            raise HTTPException(
                status_code=409,
                detail="no caption template configured — nothing to audit")
        from app.core import topic_audit as _ta
        from app.core.rich_text import to_telegram_html as _rt_at
        try:
            report = await _ta.audit_forum(
                tg_client, target_chat, expected, _rt_at(expected),
                max_scan_per_topic=int(r.max_scan_per_topic),
                max_fix=int(r.max_fix), max_topics=int(r.max_topics))
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"topic audit failed: {str(exc)[:160]}")
        t = report.get("totals", {})
        try:
            database.audit(
                "queue.audit_topics",
                detail=(f"topics={t.get('topics')} scanned={t.get('scanned')} "
                        f"media={t.get('media')} off={t.get('off_template')} "
                        f"fixed={t.get('fixed')}"))
        except Exception:
            pass
        log.info("topic audit: %s", t)
        return report

    class ProbeCaptionsIn(BaseModel):
        ids: list[int] = []
        recent: int = 0   # 3.27.16: also dump the newest N chat messages

    @app.post("/api/queue/probe-captions", dependencies=[Depends(auth_dep)])
    async def queue_probe_captions(r: ProbeCaptionsIn = Body(...)):
        """3.27.14 — read the RAW caption of specific destination messages.

        The owner reports concrete posts without his description while the
        chat-wide sweeps classify everything clean. This read-only probe
        fetches exactly those message ids through the live session and
        dumps the raw text/entities so the two views can be reconciled.
        """
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        from telethon.tl.types import Message as _TgMsg
        ids = [int(i) for i in r.ids if int(i) > 0][:50]
        out = []

        def _card(m):
            raw = getattr(m, "message", None)
            if raw is None and hasattr(m, "text"):
                raw = m.text or ""
            ents = getattr(m, "entities", None) or []
            media = getattr(m, "media", None)
            fsize = fdur = None
            doc = getattr(media, "document", None) if media else None
            if doc is not None:
                fsize = getattr(doc, "size", None)
                fdur = getattr(getattr(doc, "duration", None), "seconds", None)
            return {
                "id": int(m.id),
                "from_id": getattr(getattr(m, "sender_id", None),
                                   "user_id", None),
                "has_media": media is not None,
                "grouped_id": getattr(m, "grouped_id", None),
                "file_size": fsize,
                "duration_s": fdur,
                "date": str(getattr(m, "date", "")),
                "raw_len": len(raw or ""),
                "raw_head": (raw or "")[:120],
                "entity_count": len(ents),
                "entity_types": sorted({type(e).__name__
                                        for e in ents}),
                "url_entities": sum(
                    1 for e in ents
                    if type(e).__name__ in ("MessageEntityTextUrl",
                                            "MessageEntityUrl")),
            }

        if int(r.recent) > 0:
            n = 0
            async for m in tg_client.iter_messages(target_chat,
                                                   limit=int(r.recent)):
                out.append(_card(m))
                n += 1
                if n >= int(r.recent):
                    break
            return {"ok": True, "messages": out}
        msgs = await tg_client.get_messages(target_chat, ids=ids)
        if isinstance(msgs, _TgMsg):
            msgs = [msgs]
        for m in msgs:
            if m is None:
                continue
            out.append(_card(m))
        return {"ok": True, "messages": out}

    class RefreshCaptionsIn(BaseModel):
        ids: list[int] = []

    @app.post("/api/queue/refresh-captions", dependencies=[Depends(auth_dep)])
    async def queue_refresh_captions(r: RefreshCaptionsIn = Body(...)):
        """3.27.17 — force Telegram to re-render specific captions.

        The owner's Desktop AND phone both show caption-less media while
        the API reports the template present on every message — the
        clients keep a stale render of the pre-caption state. A normal
        re-edit is refused by Telegram (MessageNotModified), which also
        pushes no update. So: edit to the template; when Telegram says
        "not modified", re-edit with a trailing space (visually
        identical) — the accepted edit forces every client to re-render
        the message. Edit-only, no deletions (owner order 03.01).
        """
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        from app.core import rules as _rl_rf
        _resolver = rule_resolver
        if _resolver is None:
            _resolver = _rl_rf.RuleResolver(database.conn)
        cfg = _resolver.effective(None, None)
        expected = _rl_rf.apply_caption(
            cfg, "", _rl_rf.caption_vars(
                source_title="", source_username="", date="", time="",
                original_caption="", category="", source_link=""))
        if not expected:
            raise HTTPException(status_code=409,
                                detail="no caption template configured")
        from app.core.rich_text import to_telegram_html as _rt_rf
        ids = [int(i) for i in r.ids if int(i) > 0][:60]
        results = []
        for mid in ids:
            try:
                m = await tg_client.get_messages(target_chat, ids=mid)
                if m is None:
                    results.append({"id": mid, "ok": False,
                                    "why": "not found"})
                    continue
                for text in (expected, expected + "\u200b"):
                    try:
                        await tg_client.edit_message(
                            target_chat, mid, text=_rt_rf(text),
                            parse_mode="HTML")
                        results.append({"id": mid, "ok": True,
                                        "forced": text != expected})
                        break
                    except Exception as exc:
                        if "not modified" in str(exc).lower():
                            continue  # try the trailing-space variant
                        results.append({"id": mid, "ok": False,
                                        "why": str(exc)[:120]})
                        break
                else:
                    results.append({"id": mid, "ok": False,
                                    "why": "edit refused"})
            except Exception as exc:
                if "floodwait" in type(exc).__name__.lower():
                    results.append({"id": mid, "ok": False,
                                    "why": f"floodwait {exc}"[:80]})
                    break
                results.append({"id": mid, "ok": False,
                                "why": str(exc)[:120]})
                break
            await asyncio.sleep(2.0)
        done = sum(1 for x in results if x["ok"])
        try:
            database.audit("queue.refresh_captions",
                           detail=f"count={len(results)} ok={done}")
        except Exception:
            pass
        log.info("refresh captions: %d/%d", done, len(results))
        return {"ok": True, "done": done, "results": results}

    class ForwardToSavedIn(BaseModel):
        ids: list[int]

    @app.post("/api/queue/forward-to-saved", dependencies=[Depends(auth_dep)])
    async def queue_forward_to_saved(r: ForwardToSavedIn = Body(...)):
        """3.27.18 — copy specific chat messages to the owner's Saved
        Messages through the session, to compare the forum render with a
        standalone copy (caption display diagnostics)."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        ids = [int(i) for i in r.ids if int(i) > 0][:30]
        try:
            res = await tg_client.forward_messages("me", ids,
                                                   from_peer=target_chat)
            out = [int(m.id) for m in getattr(res, "messages", []) or []]
        except Exception as exc:
            raise HTTPException(status_code=502,
                                detail=f"forward failed: {str(exc)[:160]}")
        try:
            database.audit("queue.forward_to_saved",
                           detail=f"ids={ids} sent={len(out)}")
        except Exception:
            pass
        log.info("forward to saved: %d/%d", len(out), len(ids))
        return {"ok": True, "saved_ids": out}

    class DedupBackfillIn(BaseModel):
        limit: int = 3000

    @app.post("/api/queue/dedup-backfill", dependencies=[Depends(auth_dep)])
    async def queue_dedup_backfill(r: DedupBackfillIn = Body(...)):
        """3.27.19 — seed the content-fingerprint registry from the files
        ALREADY delivered to the forum (one-shot). Reads the newest
        ``limit`` messages of the target chat through the session (read-only)
        and registers every document fingerprint, so a repost of an existing
        file is filtered from now on."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        from app.core.dedup import fingerprint_from_media
        limit = max(1, min(int(r.limit), 5000))
        scanned = registered = 0
        async for m in tg_client.iter_messages(target_chat, limit=limit):
            scanned += 1
            fp = fingerprint_from_media(m)
            if fp is None or not fp.keys():
                continue
            try:
                if database.content_dup(fp) is None:
                    database.content_register(fp, int(m.id), target_chat)
                    registered += 1
            except Exception:
                continue
        try:
            database.audit("queue.dedup_backfill",
                           detail=f"scanned={scanned} registered={registered}")
        except Exception:
            pass
        log.info("dedup backfill: scanned=%d registered=%d", scanned,
                 registered)
        return {"ok": True, "scanned": scanned, "registered": registered}

    class RebuildFramePairsIn(BaseModel):
        limit: int = 20
        dry_run: bool = True

    @app.post("/api/queue/rebuild-frame-pairs", dependencies=[Depends(auth_dep)])
    async def queue_rebuild_frame_pairs(r: RebuildFramePairsIn = Body(...)):
        """3.27.21 — rebuild the self-made «frame + video» pairs (owner
        decision 03.01: keep the «frame + video» album format, rebuild the
        historical pairs into it).

        A pair is a queue row we delivered as a TWO-element group
        (``delivered_msg_ids`` of length 2, ``grouped_id`` NULL — the old
        frame+video send). For each pair: verify the source message still
        exists, DELETE the old group (owner-authorized), drop the old
        fingerprints + the ``sent`` guard and flip the row back to pending,
        so the normal processor re-delivers it as a fresh «frame + video»
        album with the full caption (the caption lives on BOTH members,
        visible under the frame element — Telegram renders group captions
        once, under the first element).

        Paced: 2 s between pairs; aborts the batch on FloodWait."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        limit = max(1, min(int(r.limit), 500))
        rebuilt = _rebuilt_ids(database)
        pairs = _frame_pair_candidates(database.conn, limit,
                                       exclude=rebuilt)
        if r.dry_run:
            return {"ok": True, "dry_run": True, "candidates": len(pairs),
                    "already_rebuilt": len(rebuilt),
                    "sample": [p["ids"] for p in pairs[:10]]}
        deleted = skipped = failed = 0
        flood_after = None
        details = []
        for p in pairs:
            try:
                st, why = await _rebuild_one_pair(tg_client, p, target_chat)
            except Exception as exc:
                name = type(exc).__name__
                if "FloodWait" in name:
                    flood_after = getattr(exc, "seconds", 60)
                    details.append({"queue_id": p["queue_id"],
                                    "status": "flood_abort",
                                    "seconds": flood_after})
                    break
                failed += 1
                details.append({"queue_id": p["queue_id"],
                                "status": "failed", "why": str(exc)[:120]})
                continue
            if st == "deleted":
                try:
                    database.dedup_forget(p["ids"])
                    database.rebuild_reset(p["queue_id"], p["source_id"],
                                           p["tg_msg_id"])
                except Exception as exc:
                    failed += 1
                    details.append({"queue_id": p["queue_id"],
                                    "status": "reset_failed",
                                    "why": str(exc)[:120]})
                    continue
                deleted += 1
                rebuilt.add(int(p["queue_id"]))
                _save_rebuilt_ids(database, rebuilt)
                details.append({"queue_id": p["queue_id"],
                                "ids": p["ids"], "status": "deleted"})
            else:
                skipped += 1
                details.append({"queue_id": p["queue_id"],
                                "status": st, "why": why[:120]})
            await asyncio.sleep(2.0)
        try:
            database.audit("queue.rebuild_frame_pairs",
                           detail=f"deleted={deleted} skipped={skipped}"
                                  f" failed={failed} flood={flood_after}")
        except Exception:
            pass
        log.info("rebuild frame pairs: deleted=%d skipped=%d failed=%d",
                 deleted, skipped, failed)
        return {"ok": True, "dry_run": False, "candidates": len(pairs),
                "deleted": deleted, "skipped": skipped, "failed": failed,
                "flood_after_s": flood_after, "details": details}

    class RetryDeadLetterIn(BaseModel):
        limit: int = 200
        dry_run: bool = False

    @app.post("/api/queue/retry-dead-letter", dependencies=[Depends(auth_dep)])
    async def queue_retry_dead_letter(r: RetryDeadLetterIn = Body(...)):
        """3.27.12 — re-queue permanently failed items.

        Prod finding (02.01): 134 videos from uncategorized sources were
        dead-lettered with "no destination topic" and never delivered
        (owner: пропущенные посты). With the 3.27.12 default-category
        fallback in place, flipping these rows back to pending lets the
        normal processor deliver them through the standard path (rules,
        dedup via ``sent``, idempotency) — no special case at send time.
        """
        rows = database.conn.execute(
            "SELECT id FROM queue WHERE status='dead_letter' "
            "ORDER BY id LIMIT ?", (int(r.limit),)).fetchall()
        ids = [int(x[0]) for x in rows]
        if not r.dry_run and ids:
            database.conn.execute(
                "UPDATE queue SET status='pending', attempts=0, "
                "lease_until=NULL, lease_owner=NULL, next_attempt_at=?, "
                "last_error=NULL WHERE id IN ("
                + ",".join("?" * len(ids)) + ")",
                (time.time(), *ids))
            database.conn.commit()
        try:
            database.audit(
                "queue.retry_dead_letter",
                detail=f"count={len(ids)} dry_run={bool(r.dry_run)}")
        except Exception:
            pass
        log.info("retry dead-letter: count=%d dry_run=%s", len(ids),
                 bool(r.dry_run))
        return {"ok": True, "count": len(ids), "ids": ids,
                "dry_run": bool(r.dry_run)}

    class CatchupIn(BaseModel):
        max_scan: int = 200   # history cap per source
        chat_id: int | None = None  # None = every configured source

    @app.post("/api/queue/catchup", dependencies=[Depends(auth_dep)])
    async def queue_catchup(r: CatchupIn = Body(...)):
        """3.27.5 — replay source posts missed while the service was down.

        Intake is event-driven, so a downtime window (crash, deploy, burned
        session) loses every post that arrived in it. This endpoint (and the
        startup catch-up task) walk each source's history and replay anything
        newer than the last captured message id through the normal intake
        path. The path is idempotent, so replays never duplicate."""
        if tg_client is None:
            raise HTTPException(status_code=503,
                                detail="telegram client unavailable")
        if catchup_handle is None:
            raise HTTPException(
                status_code=409,
                detail="catchup handle not configured for this app instance")
        from app.core import catchup as _cu
        try:
            report = await _cu.catchup_all(
                tg_client, database.conn, catchup_handle,
                max_scan=int(r.max_scan),
                only_chat=(int(r.chat_id) if r.chat_id is not None
                           else None),
                skip_chats=((int(target_chat),)
                            if target_chat and not r.chat_id else ()))
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"catchup failed: {str(exc)[:160]}")
        t = report.get("totals", {})
        try:
            database.audit(
                "queue.catchup",
                detail=(f"sources={t.get('sources')} scanned={t.get('scanned')} "
                        f"fed={t.get('fed')} errors={t.get('errors')}"))
        except Exception:
            pass
        log.info("catchup: %s", t)
        return report

    @app.post("/api/queue/{task_id}/verify-retry", dependencies=[Depends(auth_dep)])
    def queue_verify_retry(task_id: int):
        """Operator confirms a delivery_unknown task may be retried.

        Honest failure split (product-completion): 404 = task missing;
        409 = task exists but is NOT delivery_unknown (e.g. succeeded or
        still sending) and must not be reset — re-sending a delivered task
        would be a duplicate."""
        row = queue.get(task_id)
        if not row:
            raise HTTPException(status_code=404, detail="task not found")
        ok = queue.verify_and_retry(task_id)
        if not ok:
            raise HTTPException(
                status_code=409,
                detail=(f"only delivery_unknown tasks can be verified for retry "
                        f"(current status: {row.get('status')})"))
        return {"ok": True}

    # -- intake errors (FR-02, product-completion) --------------------------
    # Messages whose capture / queue-add FAILED are journaled by the intake
    # pipeline (app.py) and surfaced here: the operator sees the cause, can
    # dismiss the record, or safely re-add the message when possible.

    @app.get("/api/intake-errors", dependencies=[Depends(auth_dep)])
    def intake_errors_list(include_resolved: int = 0, limit: int = 100):
        if intake_store is None:
            return {"items": [], "open": 0}
        items = intake_store.list(include_resolved=bool(include_resolved),
                                  limit=max(1, min(int(limit), 500)))
        return {"items": items, "open": intake_store.open_count()}

    @app.post("/api/intake-errors/{error_id}/dismiss", dependencies=[Depends(auth_dep)])
    def intake_error_dismiss(error_id: int):
        if intake_store is None or not intake_store.dismiss(error_id):
            raise HTTPException(status_code=404, detail="open intake error not found")
        return {"ok": True}

    @app.post("/api/intake-errors/{error_id}/retry", dependencies=[Depends(auth_dep)])
    async def intake_error_retry(error_id: int):
        """Safely re-add the failed message. The re-add itself (work_queue
        enqueue or media re-capture) lives in the app-level `intake_readd`
        callable; a failure re-journals the error (occurrences++) instead of
        silently dropping it."""
        if intake_store is None:
            raise HTTPException(status_code=404, detail="intake journal unavailable")
        row = intake_store.get(error_id)
        if not row or row.get("status") != "open":
            raise HTTPException(status_code=404, detail="open intake error not found")
        if row.get("stage") == "album_overflow":
            # FR-02 (data-integrity pass): retry CANNOT repair an over-cap
            # group (Telegram's 10-item server limit). Never pretend to
            # "recover" it — tell the operator what to do instead.
            raise HTTPException(
                status_code=409,
                detail=("группа превышает лимит Telegram в 10 элементов — "
                        "повтор не исправит аномалию; скрыйте запись или "
                        "обработайте пост вручную (автоотправка группы "
                        "отклоняется)"))
        if intake_readd is None:
            raise HTTPException(status_code=409, detail="re-add unavailable")
        try:
            await intake_readd(row)
        except Exception as exc:  # honest re-journal, then 409
            intake_store.record(
                stage=row["stage"], source_id=row["source_id"],
                tg_msg_id=row["tg_msg_id"], exc=exc,
                source_title=row.get("source_title"),
                account_id=row.get("account_id"),
                detail={"retry_of": error_id})
            raise HTTPException(
                status_code=409,
                detail=f"re-add failed: {exc.__class__.__name__}: {str(exc)[:200]}") from None
        intake_store.mark_retried(error_id)
        return {"ok": True}

    # -- source pause -----------------------------------------------------
    class PauseIn(BaseModel):
        channel_ids: list[int] = Field(min_length=1)
        duration: str = "indefinite"   # indefinite|1h|6h|12h|24h|until

    def _resume_ts(duration: str) -> float | None:
        now = time.time()
        if duration == "1h":
            return now + 3600
        if duration == "6h":
            return now + 6 * 3600
        if duration == "12h":
            return now + 12 * 3600
        if duration == "24h":
            return now + 24 * 3600
        return None

    @app.post("/api/sources/pause", dependencies=[Depends(auth_dep)])
    def sources_pause(p: PauseIn = Body(...)):
        until = _resume_ts(p.duration)
        for cid in p.channel_ids:
            pause_store.pause(cid, until=until)
        return {"ok": True, "paused": len(p.channel_ids),
                "resume_at": until}

    @app.post("/api/sources/resume", dependencies=[Depends(auth_dep)])
    def sources_resume(p: PauseIn = Body(...)):
        for cid in p.channel_ids:
            pause_store.unpause(cid)
        return {"ok": True, "resumed": len(p.channel_ids)}

    @app.post("/api/sources/{channel_id}/pause", dependencies=[Depends(auth_dep)])
    def source_pause_one(channel_id: int, duration: str = "indefinite"):
        pause_store.pause(channel_id, until=_resume_ts(duration))
        return {"ok": True}

    @app.post("/api/sources/{channel_id}/resume", dependencies=[Depends(auth_dep)])
    def source_resume_one(channel_id: int):
        pause_store.unpause(channel_id)
        return {"ok": True}

    class SourceAccountIn(BaseModel):
        account_id: int | None = None  # None == primary/unassigned

    @app.put("/api/sources/{channel_id}/account", dependencies=[Depends(auth_dep)])
    def source_set_account(channel_id: int, body: SourceAccountIn):
        """Bind / re-assign a configured source to a Telegram account (§6.2).

        `account_id` is the owning account (None == the primary account). The
        source must already be configured (present in the catalog); the account
        (if any) must exist. The per-account client filter and the forward
        client selection both read this binding, so the change takes effect for
        new events immediately.
        """
        if account_store is None:
            raise HTTPException(status_code=503, detail="multi-account not available")
        rows = database.all_sources()
        if channel_id not in rows:
            raise HTTPException(status_code=404, detail="source not configured")
        if body.account_id is not None and body.account_id != 1:
            if account_store.get(body.account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
        ok = account_store.set_source_account(channel_id, body.account_id)
        if not ok:
            raise HTTPException(status_code=409, detail="cannot assign source to account")
        database.audit("source.account", target=str(channel_id),
                       detail=f"account_id={body.account_id}")
        return {"ok": True, "channel_id": channel_id, "account_id": body.account_id}

    @app.get("/api/pauses", dependencies=[Depends(auth_dep)])
    def list_pauses():
        return {"paused": pause_store.list_paused()}

    # -- rules ------------------------------------------------------------
    class RulesIn(BaseModel):
        allow_video: bool | None = None
        allow_video_note: bool | None = None
        allow_animation: bool | None = None
        allow_photo: bool | None = None
        allow_document: bool | None = None
        allow_album: bool | None = None
        allow_text: bool | None = None
        min_duration: int | None = None
        max_duration: int | None = None
        min_size: int | None = None
        max_size: int | None = None
        min_resolution: int | None = None
        max_resolution: int | None = None
        include_keywords: str | None = None
        exclude_keywords: str | None = None
        keyword_mode: str | None = None
        # FR-07 (product-completion): link-vs-text split + document filters.
        # allow_link is TRI-STATE: None/absent = «follow allow_text»; the
        # string "auto" (rules endpoints only) explicitly requests storing
        # the UNSET state (global "null" setting / SQL NULL on source and
        # category rows). file_exts/file_mimes are comma-separated lists,
        # empty/None = filter inactive.
        allow_link: bool | str | None = None
        file_exts: str | None = Field(default=None, max_length=500)
        file_mimes: str | None = Field(default=None, max_length=500)
        # 3.13.0 T1.2: validate against the rules engine's lexicon. Before
        # this the API accepted anything (the 3.10 topic form offered
        # none/original/template, silently treated as "keep").
        caption_mode: str | None = Field(
            default=None, pattern="^(keep|replace|prepend|append|remove)$")
        caption_template: str | None = None
        inherit_rules: bool | None = None

    def _validate_rules(r: RulesIn) -> None:
        """allow_link tri-state validation shared by all rules PUT endpoints.
        Accepted: True, False, None/absent, and the explicit "auto" marker
        (store the UNSET state). Anything else is a client error."""
        v = r.allow_link
        if v is not None and not isinstance(v, bool) and v != "auto":
            raise HTTPException(status_code=400,
                                detail='allow_link must be true, false or "auto"')

    def _rules_payload(r: RulesIn) -> dict:
        # PATCH-style semantics on an EXPLICIT basis: fields the client
        # actually sent (pydantic model_fields_set) are kept — including an
        # explicit null, which means "CLEAR this limit" (stored as the
        # "null" marker / SQL NULL). Fields the client did not send at all
        # keep their current value. The rules form always submits the full
        # body, so clearing a numeric limit in the UI now really resets it
        # (before, every null was dropped and the old filter silently
        # survived a "Правила сохранены" toast).
        return {k: v for k, v in r.model_dump().items()
                if k in r.model_fields_set}

    @app.get("/api/rules/source/{source_id}", dependencies=[Depends(auth_dep)])
    def get_source_rules(source_id: int):
        cfg = rule_resolver.effective(source_id, database.assignment_for(source_id))
        return {"source_id": source_id, "rules": cfg.to_dict()}

    @app.put("/api/rules/source/{source_id}", dependencies=[Depends(auth_dep)])
    def put_source_rules(source_id: int, r: RulesIn = Body(...)):
        _validate_rules(r)
        rule_resolver.save_source_rules(source_id, _rules_payload(r))
        database.audit("rules.source.update", target=str(source_id), detail="source rules")
        return {"ok": True}

    @app.get("/api/rules/category/{category_id}", dependencies=[Depends(auth_dep)])
    def get_category_rules(category_id: int):
        return {"category_id": category_id,
                "rules": rule_resolver.category_partial(category_id)}

    @app.put("/api/rules/category/{category_id}", dependencies=[Depends(auth_dep)])
    def put_category_rules(category_id: int, r: RulesIn = Body(...)):
        _validate_rules(r)
        rule_resolver.save_category_rules(category_id, _rules_payload(r))
        database.audit("rules.category.update", target=str(category_id))
        return {"ok": True}

    @app.get("/api/rules/global", dependencies=[Depends(auth_dep)])
    def get_global_rules():
        return {"rules": rule_resolver.global_config().to_dict()}

    @app.put("/api/rules/global", dependencies=[Depends(auth_dep)])
    def put_global_rules(r: RulesIn = Body(...)):
        _validate_rules(r)
        for k, v in _rules_payload(r).items():
            if k == "allow_link":
                # tri-state storage: "auto" persists the explicit UNSET
                # marker ("null", read back by RuleResolver as None);
                # True/False persist "1"/"0". An explicit null has NO unset
                # state for allow_link semantics (None == auto is spelled
                # "auto"), so it is skipped, never silently pinned.
                if v is None:
                    continue
                v = "null" if v == "auto" else ("1" if v else "0")
            elif k in ("allow_video", "allow_video_note", "allow_animation",
                       "allow_photo", "allow_document", "allow_album",
                       "allow_text"):
                # boolean toggles have no "unset" state in the settings
                # store; an explicit null (which the form never sends) is
                # skipped instead of being silently stored as false.
                if v is None:
                    continue
                v = "1" if v else "0"
            elif v is None:
                # explicit clear: numeric/string filters reset to UNSET
                # (the reader parses "null" back to None / the mode default).
                v = "null"
            database.set_setting("rule." + k, str(v))
        database.audit("rules.global.update")
        return {"ok": True}

    class PreviewIn(BaseModel):
        caption_mode: str = "keep"
        caption_template: str | None = None
        original: str = ""
        source_title: str = ""
        source_username: str = ""
        category: str = ""
        # 3.13.0 T1.4: {date}/{time} were HARDCODED to a fake 12.05.2026/10:30
        # in the preview — a preview that lies. Now the caller may pass real
        # values (route-preview passes the post's ts); the default is the real
        # current time, which is what a send happening "now" would carry.
        date: str | None = None
        time: str | None = None

    @app.post("/api/rules/preview", dependencies=[Depends(auth_dep)])
    def preview(p: PreviewIn = Body(...)):
        cfg = rulesmod.RuleConfig(caption_mode=p.caption_mode,
                                  caption_template=p.caption_template)
        import time as _time
        _now = _time.localtime()
        vars_ = rulesmod.caption_vars(
            source_title=p.source_title, source_username=p.source_username,
            date=p.date or _time.strftime("%d.%m.%Y", _now),
            time=p.time or _time.strftime("%H:%M", _now),
            original_caption=p.original,
            category=p.category, source_link="https://t.me/" + p.source_username)
        preview_text = rulesmod.preview_caption(cfg, p.original, vars_)
        # 3.15.5: the rules caption is delivered to Telegram with the SAME
        # safe-HTML converter as the post editor — the preview must show the
        # same rendering («форматирование плохо сделано» fix, part 2).
        from app.core.rich_text import to_html as _rt_html
        html = _rt_html(preview_text) or ""
        return {"preview": preview_text,
                "html": '<div class="edprev">' + html + '</div>'}

    # -- topics (3.10.0 / FR-08) ------------------------------------------
    # First-class routing destinations. ADDITIVE: the `routing_mode` setting
    # (default "legacy") keeps the historical single-target behaviour unless the
    # operator opts into "topics". The preview endpoints use the SAME evaluate()
    # + apply_caption() as the send path (app/core/topics.py), so what the UI
    # shows is exactly what gets delivered.
    from app.core import topics as topics_mod

    class TopicIn(BaseModel):
        name: str = ""
        enabled: bool = True
        chat_id: int | None = None
        topic_id: int | None = None
        priority: int = 0
        source_ids: list[int] = []
        category_ids: list[int] = []
        allow_video: bool | None = None
        allow_video_note: bool | None = None
        allow_animation: bool | None = None
        allow_photo: bool | None = None
        allow_document: bool | None = None
        allow_album: bool | None = None
        allow_text: bool | None = None
        min_duration: int | None = None
        max_duration: int | None = None
        min_size: int | None = None
        max_size: int | None = None
        min_resolution: int | None = None
        max_resolution: int | None = None
        include_keywords: str | None = None
        exclude_keywords: str | None = None
        keyword_mode: str | None = None
        # FR-07 (product-completion): same additions as RulesIn.
        allow_link: bool | None = None
        file_exts: str | None = Field(default=None, max_length=500)
        file_mimes: str | None = Field(default=None, max_length=500)
        # 3.13.0 T1.2: same lexicon validation as RulesIn.
        caption_mode: str | None = Field(
            default=None, pattern="^(keep|replace|prepend|append|remove)$")
        caption_template: str | None = None

    def _topic_policy(t: TopicIn) -> dict:
        d = t.model_dump()
        return {k: d[k] for k in topics_mod.POLICY_FIELDS}

    @app.get("/api/topics", dependencies=[Depends(auth_dep)])
    @locked
    def list_topics():
        return {"routing_mode": database.get_routing_mode(),
                "topics": [t.to_dict() for t in database.list_topics()]}

    @app.put("/api/topics/routing-mode", dependencies=[Depends(auth_dep)])
    @locked
    def set_routing_mode(body: dict = Body(...)):
        mode = (body or {}).get("routing_mode")
        try:
            database.set_routing_mode(mode)
        except (ValueError, TypeError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        database.audit("topics.routing_mode", detail=mode)
        return {"ok": True, "routing_mode": database.get_routing_mode()}

    @app.get("/api/topics/{topic_id}", dependencies=[Depends(auth_dep)])
    @locked
    def get_topic(topic_id: int):
        t = database.get_topic(topic_id)
        if t is None:
            raise HTTPException(status_code=404, detail="topic not found")
        return t.to_dict()

    # 3.13.0 T7.1/T7.2 (FR-08): per-Topic activity and error history. The
    # destination trace is the bracketed token "[dest_topic=<id>]" in the
    # event detail (written by the processor for delivered/failed/unknown
    # rows; the events schema gains no columns). LIKE with a parameterized
    # value: the token is exact (topic 1 never matches topic 12) and no user
    # input touches the pattern.
    @app.get("/api/topics/{topic_id}/activity", dependencies=[Depends(auth_dep)])
    def topic_activity(topic_id: int):
        t = database.get_topic(topic_id)
        if t is None:
            raise HTTPException(status_code=404, detail="topic not found")
        pat_closed = "%[dest_topic=" + str(topic_id) + "]%"
        pat_forum = "%[dest_topic=" + str(topic_id) + "; forum=%"
        rows = database.conn.execute(
            "SELECT ts, etype, status, error, detail, source_title, tg_msg_id "
            "FROM events WHERE detail LIKE ? OR detail LIKE ? "
            "ORDER BY ts DESC, id DESC LIMIT 300", (pat_closed, pat_forum))
        delivered, errors, unknown = [], [], []
        for r in rows:
            e = dict(r)
            e["ts"] = e["ts"] or 0
            if e["etype"] == "video.delivered":
                delivered.append(e)
            elif e["status"] == "delivery_unknown":
                unknown.append(e)
            else:
                errors.append(e)
        delivered.sort(key=lambda e: e["ts"], reverse=True)
        errors.sort(key=lambda e: e["ts"], reverse=True)
        unknown.sort(key=lambda e: e["ts"], reverse=True)
        return {"topic_id": topic_id,
                "chat_id": t.chat_id, "forum_topic": t.topic_id,
                "delivered_count": len(delivered),
                "error_count": len(errors),
                "unknown_count": len(unknown),
                "recent_delivered": delivered[:20],
                "recent_errors": (errors + unknown)[:20]}

    @app.post("/api/topics", dependencies=[Depends(auth_dep)])
    def create_topic(t: TopicIn):
        if not t.name or not t.name.strip():
            raise HTTPException(status_code=400, detail="name is required")
        if any(x.name == t.name.strip() for x in database.list_topics()):
            raise HTTPException(status_code=409, detail="topic name already exists")
        tid = database.insert_topic(
            name=t.name, enabled=t.enabled, chat_id=t.chat_id,
            forum_topic_id=t.topic_id, priority=t.priority,
            source_ids=t.source_ids, category_ids=t.category_ids,
            policy=_topic_policy(t))
        database.audit("topics.create", target=str(tid), detail=t.name.strip())
        return {"ok": True, "id": tid}

    @app.patch("/api/topics/{topic_id}", dependencies=[Depends(auth_dep)])
    @locked
    def update_topic(topic_id: int, t: TopicIn = Body(...)):
        if database.get_topic(topic_id) is None:
            raise HTTPException(status_code=404, detail="topic not found")
        # PATCH semantics: ONLY fields explicitly present in the request body
        # are changed; fields the client did not send keep their current value
        # (the db layer's _UNSET sentinel). A full-body client (the Mini App
        # form / toggle sends every field) is unaffected. This closes the
        # silent-NULL-overwrite class: a partial PATCH used to erase every
        # unsent policy column.
        provided = t.model_fields_set
        name_in = "name" in provided
        if name_in and (not t.name or not t.name.strip()):
            raise HTTPException(status_code=400, detail="name is required")
        if name_in and any(x.name == t.name.strip() and x.id != topic_id
                           for x in database.list_topics()):
            # same guarantee as create: a duplicate name is a 409 conflict,
            # never a 500 from the UNIQUE constraint.
            raise HTTPException(status_code=409,
                                detail="topic name already exists")
        d = t.model_dump()
        kwargs: dict = {}
        if name_in:
            kwargs["name"] = t.name
        for field, col in (("enabled", "enabled"), ("chat_id", "chat_id"),
                           ("topic_id", "forum_topic_id"),
                           ("priority", "priority"),
                           ("source_ids", "source_ids"),
                           ("category_ids", "category_ids")):
            if field in provided:
                kwargs[col] = d[field]
        policy = {k: d[k] for k in topics_mod.POLICY_FIELDS if k in provided}
        if policy:
            kwargs["policy"] = policy
        if not kwargs:
            return {"ok": True}  # nothing provided: nothing changes
        database.update_topic(topic_id, **kwargs)
        database.audit("topics.update", target=str(topic_id))
        return {"ok": True}

    @app.delete("/api/topics/{topic_id}", dependencies=[Depends(auth_dep)])
    @locked
    def delete_topic(topic_id: int):
        # 3.15.1 backlog: deleting a topic while ACTIVE queue tasks are still
        # routed by it would silently change their destination mid-flight.
        # Refuse honestly with the count; terminal/cancelled tasks and tasks
        # outside the topic's scope never block.
        t = database.get_topic(topic_id)
        if t is None:
            raise HTTPException(status_code=404, detail="topic not found")
        active = _count_active_tasks_for_topic(t)
        if active > 0:
            raise HTTPException(
                status_code=409,
                detail=(f"Топик используют {active} активных задач(и) в очереди. "
                        "Дождитесь их завершения или отмените задачи в очереди, "
                        "затем удалите топик."))
        database.delete_topic(topic_id)
        database.audit("topics.delete", target=str(topic_id))
        return {"ok": True}

    def _count_active_tasks_for_topic(topic) -> int:
        """ACTIVE (pending/processing/sending/retry_wait) queue tasks that the
        given topic would route. Reuses the EXACT scope matcher of the send
        path (topics.topic_matches_scope), so the guard can never claim a task
        the router would not accept.

        3.15.1 (QA owner audit #7/#8): the caller passes the already-loaded
        Topic (no second get_topic), categories come from ONE all_assignments()
        read (no N+1), and a NULL source_id can never reach the matcher (the
        send path would reject it too — queue.source_id is NOT NULL in the
        schema, the branch is purely defensive)."""
        from app.core import topics as _topics_mod
        rows = database.conn.execute(
            "SELECT source_id FROM queue WHERE deleted_at IS NULL "
            "AND status IN ('pending','processing','sending','retry_wait')"
        ).fetchall()
        if not rows:
            return 0
        assignments = database.all_assignments()
        n = 0
        for r in rows:
            sid = r["source_id"]
            if sid is None:
                continue   # defensive: the router cannot route it either
            matches, _reason = _topics_mod.topic_matches_scope(
                topic, sid, assignments.get(int(sid)))
            if matches:
                n += 1
        return n

    class TopicPreviewIn(BaseModel):
        post_id: int | None = None
        media_type: str | None = None
        text: str | None = None
        meta: dict = {}
        date: str = ""
        time: str = ""

    @app.post("/api/topics/{topic_id}/preview", dependencies=[Depends(auth_dep)])
    @locked
    def preview_topic(topic_id: int, p: TopicPreviewIn):
        t = database.get_topic(topic_id)
        if t is None:
            raise HTTPException(status_code=404, detail="topic not found")
        media_type, text = p.media_type, p.text
        source_title = source_username = category = ""
        items_count = 0
        if p.post_id is not None:
            if post_store is None:
                raise HTTPException(status_code=503, detail="post library unavailable")
            post = post_store.get(p.post_id)
            if post is None:
                raise HTTPException(status_code=404, detail="post not found")
            if media_type is None:
                media_type = _post_topic_media_type(post)
            if text is None:
                text = post.caption or ""
            items_count = len(post.items or [])
            sm = _source_meta(database, post.source_id, source_cache)
            source_title, source_username = sm.get("title") or "", sm.get("username") or ""
            cat = database.assignment_for(post.source_id)
            if cat is not None:
                c = database.get_category(cat)
                category = c["name"] if c else ""
        media_type = media_type or "other"
        compatible, reason = topics_mod.topic_compatible(t, media_type, p.meta or {}, text or "")
        types = topics_mod.preview_types(t, p.meta or {}, text or "")
        caption = topics_mod.preview_caption(
            t, text or "", source_title=source_title, source_username=source_username,
            category=category, date=p.date, time=p.time)
        is_album = media_type == "album" or items_count > 1
        # 3.15.5: render the delivered caption through the SAME safe-HTML
        # converter (preview == what Telegram receives).
        from app.core.rich_text import to_html as _rt_html
        return {"topic_id": t.id, "topic_name": t.name, "enabled": t.enabled,
                "media_type": media_type, "compatible": compatible, "reason": reason,
                "types": types, "caption": caption,
                "caption_html": (_rt_html(caption) if caption else ""),
                "items_count": items_count,
                "album_note": ("Альбом будет отправлен целиком в одну точку (не по файлам)."
                                if is_album else None)}

    class TopicRoutePreviewIn(BaseModel):
        post_id: int

    @app.post("/api/topics/route-preview", dependencies=[Depends(auth_dep)])
    @locked
    def route_preview(p: TopicRoutePreviewIn):
        """For a given post: which enabled Topics would receive it (and why).
        Uses the SAME evaluate() the send path uses AND the SAME stored
        capture-time metadata (FR-06 data-integrity pass): no None-filled
        placeholders, no fabricated verdicts for posts captured before v16."""
        if post_store is None:
            raise HTTPException(status_code=503, detail="post library unavailable")
        post = post_store.get(p.post_id)
        if post is None:
            raise HTTPException(status_code=404, detail="post not found")
        cat = database.assignment_for(post.source_id)
        media_type = _post_topic_media_type(post)
        # FR-06: the metadata the SEND path will be evaluated against.
        # post.meta is the REAL capture-time blob (anchor + every item).
        # None -> the post predates v16 storage: verdicts that need metadata
        # are honestly "unverified", never a silent pass.
        meta = {}
        meta_unknown = post.meta is None
        if not meta_unknown:
            meta = dict((post.meta.get("anchor")) or {})
        cfg = None
        if rule_resolver is not None:
            try:
                cfg = rule_resolver.effective(post.source_id, cat)
            except Exception:
                cfg = None
        # Album semantics (ONE rule, both modes, preview AND send): every
        # item must pass the category file filters; the first failing item is
        # reported with its position and reason.
        album_violation = None
        if cfg is not None and post.kind == "album" and post.meta is not None:
            pos, mid, why = rulesmod.album_item_violations(
                cfg, (post.meta.get("items")) or [])
            if pos is not None:
                album_violation = {"pos": pos, "msg_id": mid, "reason": why}
        if album_violation is not None:
            route = []
        else:
            route = topics_mod.route_topics(
                database.list_topics(), post.source_id, cat,
                media_type, meta, post.caption or "")
            for rec in route:
                t = database.get_topic(rec["topic_id"])
                if t is None:
                    continue
                # THREE honest states — never collapse them:
                #   compatible   — every active filter verified and passed
                #   unknown      — an active filter's data is not verifiable
                #   incompatible — a filter violation is proven
                missing = rulesmod.preview_sufficiency(t.policy, meta)
                rec["topic_name"] = t.name if t is not None else None
                rec["meta_unknown"] = meta_unknown
                if missing:
                    rec["meta_unverified_fields"] = missing
                # TRI-STATE PRIORITY (final blocker closure pass):
                # INCOMPATIBLE > UNKNOWN > COMPATIBLE. A PROVEN violation
                # (evaluate() found a violated filter on data we HAVE) is
                # never masked by other unknown fields — absence of extra
                # metadata cannot undo a demonstrated breach. Exception:
                # with metadata ENTIRELY absent, the file-filter refusal is
                # "cannot verify" (an allowed file may exist) — UNKNOWN.
                proven = (rec["reason"] is not None and not (
                    meta_unknown
                    and rulesmod.file_refusal_is_unverifiable(
                        t.policy, meta, rec["reason"])))
                if proven:
                    rec["state"] = "incompatible"
                elif missing:
                    rec["state"] = "unknown"
                else:
                    rec["state"] = "compatible"
            for rec in route:
                if rec.get("state") != "unknown":
                    continue
                rec["destination"] = (
                    ("чат " + str(rec["chat_id"]) +
                     (" · топик " + str(rec["topic_forum_id"])
                      if rec.get("topic_forum_id") is not None else ""))
                    if rec.get("chat_id") is not None else "целевой канал")
                rec["reason"] = rec.get("reason") or (
                    "совместимость не подтверждена: нет данных ("
                    + ", ".join(rec["meta_unverified_fields"]) + ")")
        unknown = [r for r in route if r.get("state") == "unknown"]
        names = {r["topic_id"]: (database.get_topic(r["topic_id"]).name
                                 if database.get_topic(r["topic_id"]) else "?")
                 for r in route}
        # PREVIEW == SEND (3.10.1): show the exact per-destination caption the
        # processor will render (Topic policy, same preview_caption function).
        sm = _source_meta(database, post.source_id, source_cache)
        date_str, time_str = _post_preview_dt(post)
        captions = {}
        for r in route:
            t = database.get_topic(r["topic_id"])
            if t is not None:
                captions[str(r["topic_id"])] = topics_mod.preview_caption(
                    t, post.caption or "",
                    source_title=sm.get("title") or "",
                    source_username=sm.get("username") or "",
                    category=("" if cat is None else
                              (database.get_category(cat) or {}).get("name", "")),
                    date=date_str, time=time_str)
        return {"post_id": post.id, "routing_mode": database.get_routing_mode(),
                "route": route,
                "destinations": topics_mod.allowed_destinations(route),
                "topic_names": names, "captions": captions,
                # FR-06 (product-completion): the LEGACY route too — the
                # single target chat plus the SAME evaluate() verdict the
                # auto-send path will reach, so the preview never invents a
                # route it cannot verify.
                "target_chat": target_chat,
                "legacy": _legacy_route_preview(post, cat, media_type, cfg),
                "meta_unknown": meta_unknown,
                "album_violation": album_violation,
                # The explicit three-state model for the frontend — `route`
                # and `destinations` keep their existing contract.
                "unknown_destinations": unknown}

    def _legacy_route_preview(post, cat, media_type, cfg=None):
        """FR-06: legacy-mode destination + compatibility via the real rules
        and the REAL stored capture-time metadata. Never raises: on any
        infrastructure gap the verdict is honestly UNKNOWN rather than
        fabricated. An allowed verdict is only returned when the active
        numeric filters could actually be verified against the metadata."""
        out = {"target_chat": target_chat, "allowed": None, "reason": None}
        if rule_resolver is None:
            out["reason"] = "проверка совместимости недоступна (правила не инициализированы)"
            return out
        try:
            if cfg is None:
                cfg = rule_resolver.effective(post.source_id, cat)
            # FR-06: REAL stored metadata, not None placeholders.
            meta = {}
            if post.meta is not None:
                meta = dict(post.meta.get("anchor") or {})
            if post.kind == "album" and post.meta is not None:
                pos, mid, why = rulesmod.album_item_violations(
                    cfg, (post.meta.get("items")) or [])
                if pos is not None:
                    out["allowed"] = False
                    out["reason"] = (f"элемент альбома №{pos}"
                                     f"{f' (сообщение {mid})' if mid else ''}: "
                                     f"{why}")
                    return out
            # Numeric/file filters active but unverifiable (old post, or the
            # field never arrived): honest UNKNOWN — evaluate() silently
            # skips None-valued fields, so its verdict would be a false pass.
            # TRI-STATE PRIORITY (final blocker closure pass): run evaluate()
            # FIRST and let a PROVEN violation win — an unrelated missing
            # field must not mask a demonstrated breach (and vice versa, a
            # violated type/keyword on a metadata-less post is INCOMPATIBLE,
            # never "unknown").
            missing = rulesmod.preview_sufficiency(cfg, meta)
            allowed, reason = rulesmod.evaluate(
                cfg, media_type or "other", meta, post.caption or "")
            if not allowed and not (
                    post.meta is None
                    and rulesmod.file_refusal_is_unverifiable(cfg, meta,
                                                              reason)):
                out["allowed"] = False
                out["reason"] = reason
            elif missing:
                out["allowed"] = None
                out["reason"] = ("метаданные не подтверждены ("
                                 + ", ".join(missing)
                                 + "): фильтр не проверен")
            else:
                out["allowed"] = bool(allowed)
                out["reason"] = reason
        except Exception:
            out["reason"] = "проверка совместимости не выполнена (внутренняя ошибка)"
        return out

    # -- monitoring -------------------------------------------------------
    @app.get("/api/monitoring", dependencies=[Depends(auth_dep)])
    def monitoring():
        from app.core import monitoring as mon
        qcounts = queue.counts()
        sources_list = source_cache.get() if source_cache else []
        health = mon.source_health(database, events, pause_store, sources_list)
        cats = database.list_categories()
        cat_names = {c["id"]: c["name"] for c in cats}
        return {
            "queue": qcounts,
            # Worker/pipeline liveness (§7.3): a live process can still have a
            # wedged worker. stale_inflight>0 means in-flight tasks are past their
            # lease without progress, so the UI/alert can flag a stall instead of
            # showing a green "everything is fine".
            "worker": _worker_health(queue),
            "sources": {
                "total": len(sources_list),
                "health": health,
                "by_status": mon.summarize(health),
            },
            "categories": len(cats),
            "category_names": cat_names,
            "ts": time.time(),
        }

    # -- settings ---------------------------------------------------------
    class SettingsIn(BaseModel):
        # 3.15.1 (QA owner audit #5): server-side range validation — the UI
        # min/max attributes alone were cosmetic (any int was stored).
        queue_max_parallel: int | None = Field(default=None, ge=1, le=16)
        queue_max_attempts: int | None = Field(default=None, ge=1, le=100)
        ai_enabled: bool | None = None

    @app.get("/api/settings", dependencies=[Depends(auth_dep)])
    def get_settings():
        return {"settings": database.all_settings()}

    @app.put("/api/settings", dependencies=[Depends(auth_dep)])
    def put_settings(s: SettingsIn = Body(...)):
        if s.queue_max_parallel is not None:
            database.set_setting("queue_max_parallel", str(s.queue_max_parallel))
        if s.queue_max_attempts is not None:
            database.set_setting("queue_max_attempts", str(s.queue_max_attempts))
        if s.ai_enabled is not None:
            database.set_setting("ai_enabled", "1" if s.ai_enabled else "0")
        database.audit("settings.update")
        return {"ok": True}

    # -- export -----------------------------------------------------------
    # 3.15.1 security (QA owner audit #1/#2): export/import is a FULL config
    # takeover (routes, rules, sources) — owner-only. The JSON export used to
    # be readable by any granted user; even with the auth.* key filter the
    # routing config itself must not be portable by non-owners.
    @app.get("/api/export", dependencies=[Depends(auth_dep)])
    def export(x_init_data: str = Header(default="", alias="X-Init-Data")):
        _require_owner(x_init_data)
        return importexport.export_json(database, pause_store)

    @app.get("/api/export/csv", dependencies=[Depends(auth_dep)])
    def export_csv(x_init_data: str = Header(default="", alias="X-Init-Data")):
        _require_owner(x_init_data)
        from fastapi.responses import Response
        return Response(importexport.export_csv(database), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=sources.csv"})

    # -- import -----------------------------------------------------------
    @app.post("/api/import", dependencies=[Depends(auth_dep)])
    def do_import(payload: dict = Body(...),
                  x_init_data: str = Header(default="", alias="X-Init-Data")):
        _require_owner(x_init_data)
        try:
            if db_lock is not None:
                with db_lock:
                    result = importexport.apply_import(database, payload)
            else:
                result = importexport.apply_import(database, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        database.audit("import", detail=str(result))
        return result

    # -- quick add source -------------------------------------------------
    class AddSourceIn(BaseModel):
        ref: str = Field(min_length=1, max_length=200)

    @app.post("/api/add-source", dependencies=[Depends(auth_dep)])
    async def add_source(a: AddSourceIn = Body(...)):
        from app.core import quickadd
        result = await quickadd.resolve_and_add(
            tg_client, database, ref=a.ref, db_lock=db_lock)
        database.audit("source.add", target=result.get("title"))
        return result

    # -- backup -----------------------------------------------------------
    @app.get("/api/backup", dependencies=[Depends(auth_dep)])
    def backup_info():
        from app.core import backup
        return backup.backup_info(database)

    @app.post("/api/backup/create", dependencies=[Depends(auth_dep)])
    def backup_create():
        from app.core import backup
        database.audit("backup.create")
        return backup.create_backup()

    class RestoreIn(BaseModel):
        backup_path: str = Field(min_length=1)

    @app.post("/api/backup/restore", dependencies=[Depends(auth_dep)])
    def backup_restore(r: RestoreIn):
        from app.core import backup
        plan = backup.restore_plan(database, r.backup_path)
        database.audit("backup.restore.plan", target=r.backup_path)
        return plan

    # -- storage: disk diagnostics + safe cleanup (3.7.6 §9) ---------------
    def _storage_data_dir() -> Path | None:
        return Path(frame_dir).parent if frame_dir else None

    @app.get("/api/storage", dependencies=[Depends(auth_dep)])
    def storage_report():
        """Read-only disk-usage diagnostics (auth: any allowed user)."""
        from app.core import storage
        dd = _storage_data_dir()
        if dd is None:
            raise HTTPException(status_code=503, detail="storage unavailable")
        return storage.storage_report(database.conn, dd)

    class StorageCleanIn(BaseModel):
        dry_run: bool = False

    @app.post("/api/storage/clean")
    @locked
    def storage_clean(r: StorageCleanIn = Body(...),
                      x_init_data: str = Header(default="", alias="X-Init-Data")):
        """Owner-only, idempotent cleanup of orphans + old restore-safety files.

        Identity-gated (like user management), NOT behind the access grant, so
        the owner can tidy disk state even while their own grant is locked.
        """
        from app.core import storage
        owner = _require_owner(x_init_data)
        dd = _storage_data_dir()
        if dd is None:
            raise HTTPException(status_code=503, detail="storage unavailable")
        res = storage.clean_storage(database.conn, dd, dry_run=r.dry_run)
        if not r.dry_run:
            database.audit("storage.clean", target=str(res["removed_count"]), user_id=owner)
        return res

    class StoragePurgeIn(BaseModel):
        # 3.15.9: the owner asked for a cache he can clear himself —
        # «кадры можно убирать в кэш, который потом при необходимости я
        # смогу очистить». Both targets are pure caches (re-derivable /
        # re-downloadable); user data is never touched.
        frames: bool = False
        media_cache: bool = False
        dry_run: bool = False

    @app.post("/api/storage/purge")
    @locked
    def storage_purge(r: StoragePurgeIn = Body(...),
                      x_init_data: str = Header(default="", alias="X-Init-Data")):
        """Owner-only full purge of the frames dir and/or the media cache."""
        from app.core import storage
        if not (r.frames or r.media_cache):
            raise HTTPException(status_code=400,
                                detail="nothing to purge (frames/media_cache)")
        owner = _require_owner(x_init_data)
        dd = _storage_data_dir()
        if dd is None:
            raise HTTPException(status_code=503, detail="storage unavailable")
        res = storage.purge_caches(database.conn, dd, frames=r.frames,
                                   media_cache=r.media_cache, dry_run=r.dry_run)
        if not r.dry_run:
            database.audit("storage.purge",
                           target=f"frames={r.frames},media={r.media_cache}",
                           user_id=owner)
        return res

    # -- audit ------------------------------------------------------------
    @app.get("/api/audit", dependencies=[Depends(auth_dep)])
    def audit_log(limit: int = Query(100, ge=1, le=500)):
        return {"items": database.recent_audit(limit)}

    # 3.16.3 (источники, 7-я формулировка владельца): TAP beacon. The fresh
    # frontend reports every source-row tap and the URL it is about to open.
    # Server-side proof of which build the owner's client actually runs —
    # the «stale client» theory becomes verifiable instead of arguable.
    class SourceTapIn(BaseModel):
        id: int
        url: str = ""

    @app.post("/api/sources/tap", dependencies=[Depends(auth_dep)])
    def source_tap(r: SourceTapIn = Body(...),
                   x_init_data: str = Header(default="",
                                             alias="X-Init-Data")):
        uid = _parse_uid(x_init_data) if x_init_data else None
        try:
            database.audit("source.tap", target=str(r.id), user_id=uid,
                           detail=r.url[:120])
        except Exception:
            pass  # a lost beacon must never break the click
        log.info("source tap uid=%s id=%s url=%s", uid, r.id, r.url[:80])
        return {"ok": True}

    @app.post("/api/sources/{source_id}/notify",
              dependencies=[Depends(auth_dep)])
    def source_notify(source_id: int):
        """3.26.0 (owner: taps into private sources STILL open nothing — two
        client-side rungs already failed): the last rung of the tap ladder.
        The BOT messages the owner the source link; a link inside a normal
        chat message ALWAYS opens natively for a member of the chat (the
        reading session account is the owner, so it is a member of all
        sources). This endpoint is the delivery guarantee of last resort."""
        meta = _source_meta(database, source_id, source_cache)
        uname = meta.get("username")
        url = (f"https://t.me/{uname}" if uname
               else f"https://t.me/c/{abs(int(source_id))}")
        token = os.environ.get("BOT_TOKEN") or ""
        owner = os.environ.get("OWNER_ID") or ""
        if not token or not owner:
            return {"ok": False, "url": url, "reason": "bot not configured"}
        try:
            import json as _json
            import urllib.parse as _up
            import urllib.request as _ur
            data = _up.urlencode({
                "chat_id": owner,
                "text": f"Открыть источник: {url}",
            }).encode()
            req = _ur.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=data)
            with _ur.urlopen(req, timeout=10) as r:
                ok = bool(_json.loads(r.read().decode()).get("ok"))
        except Exception as exc:
            log.warning("source notify failed id=%s: %s", source_id, exc)
            return {"ok": False, "url": url}
        try:
            database.audit("source.notify", target=str(source_id))
        except Exception:
            pass
        log.info("source notify sent id=%s url=%s ok=%s", source_id, url, ok)
        return {"ok": ok, "url": url}

    # -- password-gated access (3.7.0, security-sensitive) ---------------
    # These two endpoints are reached BEFORE access is granted, so they use the
    # WebApp initData (Telegram identity) but NOT the access-gate. The /auth
    # status is what the Mini App polls to decide whether to show the app.
    if access is not None:
        @app.get("/api/auth/status")
        @locked
        def auth_status(x_init_data: str = Header(default="", alias="X-Init-Data")):
            auth.verify(x_init_data)
            uid = _parse_uid(x_init_data)
            # 3.14.0 / FR-10: with the shared-password gate disabled the
            # allowed user's Telegram identity (valid signed initData,
            # verified above) IS the authorization: grant directly, no
            # password step. Revoked users and lockouts still apply — this
            # cannot become a public unauthenticated entry.
            if (not access.gate_enabled() and access.has_password()
                    and access.owner_id is not None and uid != access.owner_id
                    and not access.is_access_granted(uid)
                    and access.lockout_remaining(uid) == 0):
                access.grant_without_password(uid)
            granted = access.is_access_granted(uid)
            locked = access.lockout_remaining(uid) > 0
            is_owner = bool(auth.owner_id) and uid == auth.owner_id
            return {"authenticated": granted, "locked": locked,
                    "lockout_remaining": access.lockout_remaining(uid),
                    "expires_at": access.expires_at(uid) if granted else None,
                    # Lets the client skip the gate entirely when no password
                    # is configured (backward compatible / open access).
                    "password_configured": access.has_password(),
                    # 3.14.0: is the shared-password step active at all?
                    "gate_enabled": access.gate_enabled(),
                    # 3.7.5: allow-list state so the Mini App can show the right
                    # screen (app / login / bootstrap / "not allowed").
                    "is_owner": is_owner,
                    "allowed": access.is_allowed(uid),
                    "auth_required": auth_required,
                    "state": access.state_of(uid)}

        class AuthVerifyIn(BaseModel):
            password: str = Field(min_length=1, max_length=256)

        @app.post("/api/auth/verify")
        @locked
        def auth_verify(r: AuthVerifyIn = Body(...),
                        x_init_data: str = Header(default="", alias="X-Init-Data")):
            # @locked(): the failure counter is a read-modify-write on a shared
            # SQLite connection. Holding the db lock makes concurrent wrong
            # attempts serialize (no lost increments), which also caps brute
            # force to one hash per lock-hold. The cost is one argon2/PBKDF2
            # hash under the lock (~100-300ms) -- bounded and attacker-only.
            auth.verify(x_init_data)
            uid = _parse_uid(x_init_data)
            info = _parse_user(x_init_data)
            full_name = " ".join(x for x in (info.get("first_name"),
                                              info.get("last_name")) if x).strip() or None
            try:
                res = access.verify(uid, r.password, username=info.get("username"),
                                    name=full_name)
            except PasswordHashingUnavailable:
                # 3.14.3: argon2id hash exists but argon2-cffi is missing --
                # algorithm-unavailable state, NOT 'wrong password'. No grant,
                # no lockout escalation, controlled server error.
                raise HTTPException(status_code=503,
                                    detail="password hashing unavailable")
            # Never echo the password back or include it in any detail.
            if res["ok"]:
                # 3.9.0 / FR-10 §5: the embedded launcher bot (when enabled)
                # deletes the /start prompt it sent, so no stale message is
                # left behind. No-op when the bot is off.
                from app.core import miniapp_bot
                miniapp_bot.notify_granted(uid)
                return {"ok": True, "status": res["status"], "expires_at": res["expires_at"]}
            if res["status"] == "locked":
                return {"ok": False, "status": "locked",
                        "remaining": res["remaining"],
                        "message": "Слишком много попыток. Попробуйте позже."}
            if res["status"] == "not_authorized":
                return {"ok": False, "status": "not_authorized",
                        "remaining": 0,
                        "message": "Доступ ограничен или отозван. Обратитесь к владельцу."}
            return {"ok": False, "status": "invalid",
                    "remaining": res["remaining"],
                    "message": "Неверный пароль."}

        class AuthSetPasswordIn(BaseModel):
            # 8+ chars: this is where the shared access password is CREATED,
            # so enforce a real floor at creation (verify above stays at 1 so
            # an already-set password of any length can still be re-entered).
            password: str = Field(min_length=8, max_length=256)

        @app.post("/api/auth/set-password")
        @locked
        def auth_set_password(r: AuthSetPasswordIn = Body(...),
                              x_init_data: str = Header(default="", alias="X-Init-Data")):
            """Owner-only bootstrap / reset of the access password.

            Gated by the *owner's Telegram identity* (valid WebApp initData whose
            user.id == OWNER_ID), NOT by the access grant -- so the owner can
            safely set the FIRST password (bootstrap) or reset a forgotten one
            even while locked out. This is the controlled admin path and the
            only way to establish the password without hand-editing the DB.
            The password is hashed with Argon2id ONLY (3.14.3 fail-closed --
            503 'password hashing unavailable' if argon2-cffi is missing,
            never a PBKDF2 downgrade), never stored or logged in plaintext,
            and setting it clears any active lockout.
            """
            auth.verify(x_init_data)
            uid = _parse_uid(x_init_data)
            if uid != auth.owner_id:
                raise HTTPException(status_code=403, detail="not owner")
            was_configured = access.has_password()
            try:
                # 3.14.3 fail-closed: raises BEFORE any SQL write when
                # argon2-cffi is missing, so the old password stays intact.
                access.set_password(r.password)
            except PasswordHashingUnavailable:
                database.audit("auth.set-password", target="owner", user_id=uid,
                               detail="refused:hashing-unavailable")
                raise HTTPException(status_code=503,
                                    detail="password hashing unavailable")
            database.audit("auth.set-password", target="owner", user_id=uid,
                           detail="bootstrap" if not was_configured else "reset")
            return {"ok": True, "password_configured": True,
                    "initialized": not was_configured}

        class AuthAccessDaysIn(BaseModel):
            days: int

        @app.post("/api/auth/access-days")
        @locked
        def auth_access_days(r: AuthAccessDaysIn = Body(...),
                             x_init_data: str = Header(default="",
                                                       alias="X-Init-Data")):
            """Owner-only: set the access grant duration (1..365 days).

            Applies to new grants and renewals; already-issued grants keep
            their own expiry. Previously the Mini App DISPLAYED the value but
            the API could not change it (backlog item)."""
            _require_owner(x_init_data)
            try:
                access.set_access_days(r.days)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="срок доступа: целое число от 1 до 365 дней")
            database.audit("auth.access-days", target=str(r.days))
            return {"ok": True, "access_days": r.days}

        class AuthRevokeIn(BaseModel):
            user_id: int

        @app.post("/api/auth/revoke")
        @locked
        def auth_revoke(r: AuthRevokeIn = Body(...),
                        x_init_data: str = Header(default="", alias="X-Init-Data")):
            """Owner-only revocation of a specific user's access grant.

            Gated by the owner's Telegram identity (like set-password), so the
            owner can revoke a user's access without hand-editing the DB. The
            revoked user loses access immediately; they must re-authenticate
            (enter the password) to regain it.
            """
            auth.verify(x_init_data)
            uid = _parse_uid(x_init_data)
            if uid != auth.owner_id:
                raise HTTPException(status_code=403, detail="not owner")
            ok = access.revoke(r.user_id)
            database.audit("auth.revoke", target=str(r.user_id), user_id=uid)
            return {"ok": True, "revoked": ok, "user_id": r.user_id}

        # -- 3.7.5 allow-list user management (owner-gated) -----------------
        # Durable access control: who is *permitted* to use the app at all.
        # Distinct from /api/auth/revoke (a one-shot "log this user out now").
        # Every endpoint is identity-gated to the owner (not just hidden in the
        # UI) so a non-owner cannot grant/revoke access.
        class AccessUserIn(BaseModel):
            user_id: int = Field(gt=0)
            username: str | None = Field(default=None, max_length=64)
            name: str | None = Field(default=None, max_length=128)
            note: str | None = Field(default=None, max_length=256)

        class AccessRevokeIn(BaseModel):
            reason: str | None = Field(default=None, max_length=256)

        @app.get("/api/access/users")
        @locked
        def list_access_users(
                x_init_data: str = Header(default="", alias="X-Init-Data"),
                q: str | None = Query(default=None, max_length=128)):
            _require_owner(x_init_data)
            users = access.list_users(q=q)
            return {"owner_id": auth.owner_id, "count": len(users), "users": users}

        @app.post("/api/access/users")
        @locked
        def add_access_user(r: AccessUserIn = Body(...),
                            x_init_data: str = Header(default="", alias="X-Init-Data")):
            owner = _require_owner(x_init_data)
            res = access.add_user(r.user_id, username=r.username, name=r.name,
                                  added_by=owner, note=r.note)
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=res.get("error") or "cannot add")
            database.audit("access.add", target=str(r.user_id), user_id=owner)
            return {"ok": True, "user_id": r.user_id}

        @app.post("/api/access/users/{user_id}/revoke")
        @locked
        def revoke_access_user(user_id: int, r: AccessRevokeIn = Body(...),
                               x_init_data: str = Header(default="", alias="X-Init-Data")):
            owner = _require_owner(x_init_data)
            if user_id == auth.owner_id:
                raise HTTPException(status_code=400, detail="owner cannot be revoked")
            access.revoke_user(user_id, reason=r.reason)
            database.audit("access.revoke", target=str(user_id), user_id=owner)
            return {"ok": True, "user_id": user_id, "revoked": True}

        @app.post("/api/access/users/{user_id}/allow")
        @locked
        def allow_access_user(user_id: int,
                              x_init_data: str = Header(default="", alias="X-Init-Data")):
            owner = _require_owner(x_init_data)
            if user_id == auth.owner_id:
                raise HTTPException(status_code=400, detail="owner is always allowed")
            access.reallow_user(user_id)
            database.audit("access.allow", target=str(user_id), user_id=owner)
            return {"ok": True, "user_id": user_id, "allowed": True}

        # -- 3.14.0 / FR-10 §3.1: owner-facing password-gate management -----
        # Every endpoint below is owner-identity-gated (same pattern as
        # set-password): a non-owner gets 403 before anything is read/written.
        # The shared password itself is only ever SENT to the server in a JSON
        # body (never a URL, never logged); responses never contain hashes.
        @app.get("/api/auth/settings")
        @locked
        def auth_settings(x_init_data: str = Header(default="", alias="X-Init-Data")):
            _require_owner(x_init_data)
            users = access.list_users()
            return {
                "gate_enabled": access.gate_enabled(),
                "password_configured": access.has_password(),
                "access_days": access._grant_days(),
                "owner_id": auth.owner_id,
                "user_count": len(users),
                "active_grants": sum(1 for u in users if u["state"] == "allowed"),
                "open_access": access.open_access,
            }

        class AuthGateIn(BaseModel):
            enabled: bool
            # Disabling the gate requires an explicit confirmation flag from
            # the UI (a second, deliberate action) — guards against a stray
            # tap silently removing the password step for everyone.
            confirm: bool = False

        @app.post("/api/auth/gate")
        @locked
        def auth_gate(r: AuthGateIn = Body(...),
                      x_init_data: str = Header(default="", alias="X-Init-Data")):
            owner = _require_owner(x_init_data)
            if not r.enabled and not r.confirm:
                raise HTTPException(
                    status_code=400, detail="disabling the gate requires confirm")
            res = access.set_gate_enabled(r.enabled)
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=res.get("error"))
            database.audit("auth.gate", target="on" if r.enabled else "off",
                           user_id=owner)
            return {"ok": True, "gate_enabled": bool(r.enabled)}

        class AuthChangePasswordIn(BaseModel):
            old_password: str = Field(min_length=1, max_length=256)
            new_password: str = Field(min_length=8, max_length=256)
            confirm: str = Field(min_length=8, max_length=256)
            # When True (default) every other user's grant is revoked so all
            # of them must re-authenticate with the NEW password — a lost or
            # leaked old password cannot keep old sessions alive.
            revoke_grants: bool = True

        @app.post("/api/auth/change-password")
        @locked
        def auth_change_password(r: AuthChangePasswordIn = Body(...),
                                 x_init_data: str = Header(default="", alias="X-Init-Data")):
            owner = _require_owner(x_init_data)
            if r.new_password != r.confirm:
                raise HTTPException(status_code=400,
                                    detail="confirmation does not match")
            try:
                res = access.change_password(r.old_password, r.new_password)
            except PasswordHashingUnavailable:
                # 3.14.3 fail-closed: nothing was written (hash refused).
                raise HTTPException(status_code=503,
                                    detail="password hashing unavailable")
            if not res.get("ok"):
                code = 403 if res.get("error") == "wrong old password" else 400
                raise HTTPException(status_code=code, detail=res["error"])
            revoked = access.revoke_all_grants(owner) if r.revoke_grants else 0
            database.audit("auth.change-password", target="owner",
                           user_id=owner, detail=f"revoked={revoked}")
            return {"ok": True, "revoked_grants": revoked}

        class AuthRevokeOthersIn(BaseModel):
            confirm: bool = False

        @app.post("/api/auth/revoke-others")
        @locked
        def auth_revoke_others(r: AuthRevokeOthersIn = Body(...),
                               x_init_data: str = Header(default="", alias="X-Init-Data")):
            owner = _require_owner(x_init_data)
            if not r.confirm:
                raise HTTPException(
                    status_code=400, detail="confirm is required")
            n = access.revoke_all_grants(owner)
            database.audit("auth.revoke-others", target="all-but-owner",
                           user_id=owner, detail=f"count={n}")
            return {"ok": True, "revoked_grants": n}

    # -- posts / content management (3.7.0) -------------------------------
    if post_store is not None:
        @app.get("/api/posts", dependencies=[Depends(auth_dep)])
        def list_posts(source_id: int | None = None, kind: str | None = None,
                       q: str | None = None, limit: int = Query(100, ge=1, le=500),
                       offset: int = Query(0, ge=0),
                       published_only: int = 0):
            # 3.9.0 / FR-09: source_id is now OPTIONAL -- None returns the GLOBAL
            # "Previous Posts" catalog (all sources, newest first). The count
            # always respects the same filters as the page (incl. text/numeric q),
            # fixing the 3.8.0 count bug (§8.1: count ignored q).
            # 3.15.3: published_only=1 -> only posts whose queue task actually
            # succeeded (the UI's «только опубликованные» filter).
            pub = bool(published_only)
            # 3.27.0 (owner): find a post by the link of its PUBLISHED copy —
            # «скопировать ссылку выложенного поста в теме, взять там цифры
            # айди поста и по ним найти в мини апп». A t.me/c/<chat>/<id> link
            # carries the DESTINATION message id; map it through the queue's
            # delivered ids back to the origin post, then search by the
            # origin number (the existing numeric q path).
            if q:
                _qq = str(q).strip()
                if "t.me/" in _qq:
                    import re as _re_link
                    _ml = _re_link.search(r"(\d+)\s*/?\s*$", _qq)
                    if _ml:
                        _qq = _ml.group(1)
                if _qq.isdigit():
                    _hit = queue.conn.execute(
                        "SELECT tg_msg_id FROM queue "
                        "WHERE delivered_msg_id=? AND deleted_at IS NULL "
                        "ORDER BY id DESC LIMIT 1", (int(_qq),)).fetchone()
                    if _hit is None:
                        _hit = queue.conn.execute(
                            "SELECT tg_msg_id FROM queue WHERE "
                            "(delivered_msg_ids LIKE ? OR delivered_msg_ids "
                            "LIKE ? OR delivered_msg_ids LIKE ?) "
                            "AND deleted_at IS NULL "
                            "ORDER BY id DESC LIMIT 1",
                            (f'%[{_qq},%', f'%, {_qq},%', f'%, {_qq}]%'),).fetchone()
                    if _hit is not None:
                        q = str(int(_hit["tg_msg_id"]))
            from app.core import links as tglinks
            items = post_store.list_posts(source_id=source_id, kind=kind, q=q,
                                          limit=limit, offset=offset,
                                          published_only=pub)
            out = []
            _meta_cache: dict = {}
            for p in items:
                d = p.to_dict()
                # Honest per-post links: the ORIGINAL message (username or the
                # member-only t.me/c/ form for private supergroups) and the
                # PUBLISHED message (queue's own delivered verdict).
                src = _meta_cache.get(p.source_id)
                if src is None:
                    src = _source_meta(database, p.source_id, source_cache)
                    _meta_cache[p.source_id] = src
                d["src_link"] = tglinks.message_link(
                    chat_id=p.origin_chat, msg_id=p.origin_msg_id,
                    username=src.get("username"),
                    source_id=p.source_id).to_dict()
                publication = None
                try:
                    publication = queue.publication_for(p.source_id,
                                                        p.origin_msg_id)
                except Exception:
                    publication = None
                d["published"] = publication is not None
                d["dest_link"] = None
                if publication and publication.get("delivered_msg_id"):
                    d["dest_link"] = tglinks.message_link(
                        chat_id=publication["destination"] or target_chat,
                        msg_id=publication["delivered_msg_id"]).to_dict()
                # 3.15.7: the preview paints INSTANTLY from this list row —
                # give it the source (header title + the back-to-source
                # button) and the
                # per-item album links so the first paint is already complete
                # (src is cached per source; message_link is pure).
                d["source"] = src
                d["item_links"] = [
                    tglinks.message_link(
                        chat_id=p.origin_chat,
                        msg_id=it.get("origin_msg_id") or p.origin_msg_id,
                        username=src.get("username"),
                        source_id=p.source_id).to_dict()
                    for it in p.items
                ]
                out.append(d)
            return {"posts": out,
                    "count": post_store.count_posts(source_id=source_id, kind=kind,
                                                    q=q, published_only=pub)}

        @app.get("/api/posts/{post_id}", dependencies=[Depends(auth_dep)])
        def get_post(post_id: int, include: str | None = None):
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            from app.core import links as tglinks
            d = p.to_dict()
            # FR-09 (data-integrity pass): the REAL capture-time metadata
            # (per-item mime/file_name/duration) so the forward preview can
            # show honest document details. Detail endpoint only — the list
            # payload stays lean.
            d["meta"] = p.meta
            src = _source_meta(database, p.source_id, source_cache)
            d["source"] = src
            d["link"] = tglinks.message_link(
                chat_id=p.origin_chat, msg_id=p.origin_msg_id,
                username=src.get("username"), source_id=p.source_id).to_dict()
            # 3.13.0 T9.2: per-ITEM original links for album posts — each item
            # carries its own message id (origin_msg_id + pos), so the operator
            # can open the exact sibling in Telegram. Same honest-fallback
            # semantics as the post link (private source -> url=None + reason).
            d["item_links"] = [
                tglinks.message_link(
                    chat_id=p.origin_chat,
                    msg_id=it.get("origin_msg_id") or p.origin_msg_id,
                    username=src.get("username"),
                    source_id=p.source_id).to_dict()
                for it in p.items
            ]
            d["rendered_caption"] = _post_rendered_caption(
                p, src, database, rule_resolver).to_dict()
            # 3.15.4: the SAME text converted to safe Telegram HTML — the
            # preview shows real formatting (**bold**, links, …) instead of
            # literal markup; the send boundary applies the same conversion.
            from app.core import rich_text as _rt
            d["rendered_caption"]["html"] = _rt.to_html(
                d["rendered_caption"].get("text"))
            # 3.15.3: the PUBLISHED verdict + a link to the delivered message
            # (queue's own record — never a second notion of «опубликован»).
            try:
                publication = queue.publication_for(p.source_id, p.origin_msg_id)
            except Exception:
                publication = None
            d["published"] = publication is not None
            d["dest_link"] = None
            if publication and publication.get("delivered_msg_id"):
                d["dest_link"] = tglinks.message_link(
                    chat_id=publication["destination"] or target_chat,
                    msg_id=publication["delivered_msg_id"]).to_dict()
            # 3.15.7 (owner: «просмотр поста грузится долго»): the preview used
            # to make THREE sequential Worker->Funnel round-trips (detail,
            # route plan, forward history) plus a frame-status probe. The
            # optional include=route,forwarded folds the SAME server answers
            # into this one response; the standalone endpoints stay unchanged
            # for compatibility. Absent include = the old lean payload.
            want = {x.strip() for x in (include or "").split(",") if x.strip()}
            if "route" in want:
                try:
                    d["route_plan"] = route_preview(
                        TopicRoutePreviewIn(post_id=post_id))
                except Exception as exc:
                    log.warning("detail route_plan failed post=%s: %s", post_id, exc)
                    d["route_plan"] = None
            if "forwarded" in want:
                try:
                    d["forwarded"] = {
                        "items": database.list_forwarded(p.source_id,
                                                         p.origin_msg_id)}
                except Exception as exc:
                    log.warning("detail forwarded failed post=%s: %s", post_id, exc)
                    d["forwarded"] = {"items": []}
            # The in-memory frame-regeneration state (idle/generating/done/
            # error). Always present and free — the UI no longer needs a
            # separate /frame-status round-trip on every preview open.
            d["frame_state"] = dict(_regen_state.get(post_id) or {"state": "idle"})
            # 3.19.0 (owner: «не вижу сгенерированных описаний»): the locally
            # generated ASR description travels with the detail so the
            # preview can SHOW it, not only store it silently.
            d["description"] = _desc_text(post_id)
            return d

        class CaptionIn(BaseModel):
            caption: str = Field(max_length=100000)
            mode: str = Field(pattern="^(keep|replace|prepend|append|remove)$")
            template: str | None = Field(default=None, max_length=2000)
            # 3.13.0 T1.1: drop the explicit flag — the post returns to the
            # rules (auto-send re-renders the caption from the rules).
            reset_to_rules: bool = False

        class CaptionPreviewIn(BaseModel):
            caption: str = Field(max_length=100000)
            mode: str = Field(pattern="^(keep|replace|prepend|append|remove)$")
            template: str | None = Field(default=None, max_length=2000)
            reset_to_rules: bool = False

        @app.post("/api/posts/{post_id}/caption-preview", dependencies=[Depends(auth_dep)])
        def post_caption_preview(post_id: int, r: CaptionPreviewIn):
            """FR-05 (product-completion): render the DRAFT caption through the
            exact send mechanism (post_render.render_post_caption / the rules)
            WITHOUT saving anything. The editor shows this server-rendered text,
            so the preview can never diverge from what will be delivered.

            Returns the final text, the deliverable limit (1024 for media
            posts, 4096 for text-only), the truncation flag and the code-point
            length the UI counter should show."""
            if post_store is None:
                raise HTTPException(status_code=503, detail="post library unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            from app.core import post_render
            from app.core import rich_text as _rt
            src = _source_meta(database, p.source_id, source_cache)
            if r.reset_to_rules:
                rendered = _post_rendered_caption(p, src, database, rule_resolver)
            else:
                import dataclasses
                draft = dataclasses.replace(
                    p, caption=r.caption, caption_mode=r.mode,
                    caption_template=r.template, caption_explicit=1)
                rendered = post_render.render_post_caption(
                    draft, vars_=_caption_vars(p, src))
            rd = rendered.to_dict()
            # 3.15.4: live formatted preview for the caption editor.
            rd["html"] = _rt.to_html(rd.get("text"))
            return {"rendered": rd,
                    "over_limit": bool(rendered.truncated),
                    "length": len(rendered.text)}

        class ForwardPostRequest(BaseModel):
            post_id: int
            dest_channel: int
            use_post_caption: bool = True
            # "original" (default): faithful forward_messages (preserves caption
            # + authorship). "custom": re-send the media with the post's RENDERED
            # caption (exactly what the in-app preview shows, via post_render).
            # Albums respect Telegram's 10-media group limit.
            mode: str = Field(default="original", pattern="^(original|custom)$")
            # FR-08/FR-09 (3.10.1): forward to a Topic instead of a raw chat id.
            # When set, the server resolves (chat_id or TARGET_CHAT, forum
            # topic_id) from the Topic row — the client never has to know the
            # default target chat.
            dest_topic: int | None = Field(default=None, gt=0)
            # 3.13.0 FR-09.3: the forwarded ledger blocks an automatic re-send
            # of the same post to the same destination (409). The operator
            # explicitly allows a duplicate by sending allow_duplicate=true.
            allow_duplicate: bool = False

        @app.put("/api/posts/{post_id}/caption", dependencies=[Depends(auth_dep)])
        async def put_caption(post_id: int, r: CaptionIn):
            if r.reset_to_rules:
                p = post_store.set_caption(post_id, caption=r.caption,
                                           mode="keep", template=None,
                                           explicit=False)
            else:
                p = post_store.set_caption(post_id, caption=r.caption,
                                           mode=r.mode, template=r.template)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            out = p.to_dict()
            # 3.15.5 owner batch: a caption edit must reach the ALREADY
            # published Telegram message («при изменении поста — менялось и
            # там, где опубликовано»). Best-effort with an honest report:
            # the local save always wins; a failed edit is surfaced, never
            # silently swallowed.
            out["published_updated"] = False
            out["publish_note"] = None
            try:
                pub = queue.publication_for(p.source_id, p.origin_msg_id) \
                    if queue is not None else None
            except Exception:
                pub = None
            if pub and pub.get("delivered_msg_id"):
                try:
                    cl = None
                    if account_manager is not None:
                        cl = account_manager.client_for(None)
                    if cl is None:
                        cl = tg_client
                    if cl is None:
                        out["publish_note"] = (
                            "клиент доставки недоступен — публикация не обновлена")
                    else:
                        dest = pub.get("destination") or target_chat
                        # The caption is delivered as safe HTML — the SAME
                        # converter the send path uses (превью == отправка).
                        # 3.15.7: the text is the RENDERED caption (rules for
                        # auto posts, post_render mode/template for edited
                        # ones) — the old p.caption ignored the operator's
                        # mode/template (e.g. the prepend mode lost its prefix on
                        # the published copy).
                        from app.core.rich_text import to_telegram_html as _rt_html
                        # 3.15.7 (prod audit): album deliveries (frame photo
                        # + video share a grouped_id) carry the caption ONLY
                        # on the FIRST album member — Telegram renders the
                        # album caption from that item. queue.delivered_msg_id
                        # is the LAST sent id (the video, caption_len=0), so
                        # editing it leaves the VISIBLE copy unchanged.
                        edit_target = int(pub["delivered_msg_id"])
                        import json as _json_pub
                        try:
                            _gids = _json_pub.loads(
                                pub.get("delivered_msg_ids") or "[]")
                            if isinstance(_gids, list) and _gids:
                                edit_target = int(_gids[0])
                        except (ValueError, TypeError):
                            pass
                        cap_text = _delivered_caption_text(
                            p, database, source_cache, rule_resolver)
                        await cl.edit_message(
                            dest, edit_target,
                            text=_rt_html(cap_text) if cap_text else "",
                            parse_mode="HTML" if cap_text else None)
                        out["published_updated"] = True
                        log.info("caption edit propagated to published msg "
                                 "post=%s msg=%s", post_id,
                                 pub["delivered_msg_id"])
                except Exception as exc:
                    log.warning("caption propagation to published msg failed "
                                "post=%s: %s", post_id, exc)
                    out["publish_note"] = (
                        "сохранено локально, но опубликованное сообщение не "
                        f"обновилось: {str(exc)[:120]}")
            return out

        @app.get("/api/posts/{post_id}/forwarded", dependencies=[Depends(auth_dep)])
        def get_forwarded(post_id: int):
            """3.13.0 FR-09.3: delivery history of a post's manual forwards —
            the forward dialog shows the operator which destinations already
            received this post BEFORE they click send."""
            if post_store is None:
                raise HTTPException(status_code=503, detail="forwarding unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            return {"items": database.list_forwarded(p.source_id, p.origin_msg_id)}

        class ForwardCheckIn(BaseModel):
            post_ids: list[int] = Field(min_length=1, max_length=50)
            dest_channel: int
            dest_topic: int | None = Field(default=None, gt=0)
            mode: str = Field(default="original", pattern="^(original|custom)$")

        @app.post("/api/forward-check", dependencies=[Depends(auth_dep)])
        def forward_check(r: ForwardCheckIn):
            """3.13.0 FR-09.3: which of the selected posts were ALREADY
            forwarded to this destination. The destination is resolved exactly
            like in forward_post (Topic -> chat/forum), so the UI warning is
            precise. The dialog shows it BEFORE the operator clicks send."""
            if post_store is None:
                raise HTTPException(status_code=503, detail="forwarding unavailable")
            reply_to = None
            dest_channel = r.dest_channel
            if r.dest_topic is not None:
                t = database.get_topic(r.dest_topic)
                if t is None:
                    raise HTTPException(status_code=404, detail="topic not found")
                if t.chat_id is None and target_chat is None:
                    raise HTTPException(status_code=400,
                                        detail="topic without explicit chat cannot be forwarded")
                dest_channel = t.chat_id or target_chat
                reply_to = t.topic_id
            dups = []
            for pid in r.post_ids:
                p = post_store.get(pid)
                if p is None:
                    continue
                prev = database.forwarded_exists(
                    dest_channel, reply_to, p.source_id, p.origin_msg_id, r.mode)
                if prev is not None:
                    dups.append({"post_id": pid,
                                 "delivered_msg_id": prev["delivered_msg_id"],
                                 "ts": prev["ts"]})
            return {"duplicates": dups}

        # 3.13.0 T10.3 (FR-07): the delete dialog needs the post's ACTIVE queue
        # tasks (pending/processing/sending/retry_wait) — deleting the post
        # under a running task would leave it failing with 'post not found'.
        @app.get("/api/posts/{post_id}/queue-tasks", dependencies=[Depends(auth_dep)])
        def post_queue_tasks(post_id: int):
            if queue is None:
                raise HTTPException(status_code=503, detail="queue unavailable")
            return {"post_id": post_id,
                    "items": queue.list(post_id=post_id, limit=50)}

        class PostDeleteIn(BaseModel):
            cancel_tasks: bool = False

        @app.post("/api/posts/{post_id}/delete", dependencies=[Depends(auth_dep)])
        def delete_post(post_id: int, r: PostDeleteIn = Body(PostDeleteIn())):
            # 3.13.0 T10.3: the UI offers "cancel the tasks and delete" — do it
            # here, atomically enough: cancel first (honest per-task result),
            # then soft-delete. Cancel only touches pending/retry_wait rows
            # (queue.cancel); the dialog already refuses when active sends are
            # in flight, so a task can never be mid-delivery here.
            cancelled = 0
            if r.cancel_tasks and queue is not None:
                for t in queue.list(post_id=post_id, limit=50):
                    if t["status"] in ("pending", "retry_wait"):
                        if queue.cancel(t["id"]):
                            cancelled += 1
            ok = post_store.soft_delete(post_id)
            if not ok:
                raise HTTPException(status_code=404, detail="post not found")
            if events is not None:
                try:
                    from app.core.events import Ev
                    events.record(Ev.POST_DELETED, queue_task_id=None, status="deleted")
                except Exception:
                    pass
            return {"ok": True, "cancelled_tasks": cancelled}

        # 3.13.0 T6.3: per-post in-flight guard for MANUAL regeneration — a
        # second POST while the first is running gets a 409 (ffmpeg on the
        # same post is serial; the background first-access generation is a
        # separate path with its own _frame_tasks guard). A 10-minute TTL
        # ensures a crashed task can never wedge the button forever.
        _regen_inflight: dict[int, float] = {}
        # 3.15.5: regeneration runs in the BACKGROUND. A large video on a slow
        # MTProxy line takes minutes to download; the synchronous endpoint hit
        # the edge/WebView timeout and the owner saw «вылазит ошибка» even
        # though the server finished successfully. POST now returns 202 at
        # once; the UI polls /frame-status.
        _regen_state: dict[int, dict] = {}
        _regen_tasks: set = set()  # strong refs to background tasks (RUF006)
        # 3.15.8 (owner clicked «Новый кадр» on five videos back-to-back):
        # every generation downloads the WHOLE video through the single
        # MTProxy channel; five concurrent downloads starved each other (and
        # the owner's video streaming) into minutes of silence. Bounded to
        # two: the rest wait their turn instead of failing or crawling.
        _REGEN_CONCURRENCY = 2
        _regen_sem = asyncio.Semaphore(_REGEN_CONCURRENCY)

        @app.get("/api/posts/{post_id}/frame-status", dependencies=[Depends(auth_dep)])
        def frame_status(post_id: int):
            st = _regen_state.get(post_id)
            return st or {"state": "idle"}

        class RegenFrameIn(BaseModel):
            # 3.15.6: the owner may pin the frame to an exact second
            # («цифру разброса кадра по времени, которую можно менять»);
            # without it the moment stays random.
            at_seconds: float | None = Field(default=None, ge=0, le=172800)
            # 3.23.0 (owner: the seconds area marks the region around the
            # CURRENT frame — backward and forward, n seconds TOTAL): the
            # window replaces the exact second in the new UI; count>1
            # spreads that many frames across the window at EQUAL spacing.
            window_s: float | None = Field(default=None, ge=0, le=172800)
            count: int | None = Field(default=None, ge=1, le=8)

        @app.post("/api/posts/{post_id}/regenerate-frame", dependencies=[Depends(auth_dep)])
        async def regen_frame(post_id: int,
                              body: RegenFrameIn | None = Body(default=None)):
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            if p.kind != "video" or p.grouped_id is not None:
                raise HTTPException(status_code=409,
                                    detail="frame regeneration is for single videos only")
            now = time.time()
            for _k in [k for k, t0 in _regen_inflight.items() if now - t0 > 600]:
                _regen_inflight.pop(_k, None)
            # 3.23.0 window/batch validation (owner FR). IMPORTANT: this
            # runs BEFORE the in-flight marker — a rejected batch must NOT
            # leave the post locked (prod probe caught that).
            _win = (body.window_s if body is not None else None)
            _cnt = (body.count if body is not None
                    and body.count is not None else 1)
            if _cnt > 1 and not (_win is not None and _win > 0):
                raise HTTPException(
                    status_code=409,
                    detail="batch frame generation needs a window in seconds")
            if post_id in _regen_inflight:
                raise HTTPException(
                    status_code=409,
                    detail="frame regeneration already in progress")
            _regen_inflight[post_id] = now
            _regen_state[post_id] = {"state": "generating", "started_at": now}
            _at = (body.at_seconds if body is not None else None)
            # 3.15.7 (owner: «Новый кадр — постоянно какая-то ошибка»): a
            # manual regeneration left NO trace in the journal (only the
            # background generator logged), so a failing attempt was
            # undiagnosable. Log every start and outcome with its duration.
            log.info("manual frame regen start post=%s at=%s", post_id, _at)

            async def _run():
                _t0 = time.monotonic()
                async with _regen_sem:
                    try:
                        _body = globals().get("_regen_body_for_test") \
                            or _regen_frame_body
                        _extra: dict = {}
                        if _win:
                            _extra["window_s"] = _win
                        if _cnt > 1:
                            _extra["count"] = _cnt
                        out = await _body(post_id, p, at_seconds=_at,
                                          **_extra)
                        _regen_state[post_id] = {"state": "done", **out}
                        log.info("manual frame regen done post=%s in %.1fs at=%.2fs "
                                 "published_updated=%s%s", post_id,
                                 time.monotonic() - _t0, out.get("at_seconds") or 0.0,
                                 out.get("published_updated"),
                                 (" note=" + str(out.get("publish_note")))
                                 if out.get("publish_note") else "")
                    except HTTPException as e:
                        _regen_state[post_id] = {
                            "state": "error", "detail": str(e.detail)}
                        log.warning("manual frame regen failed post=%s in %.1fs: %s",
                                    post_id, time.monotonic() - _t0, e.detail)
                    except Exception as e:  # pragma: no cover - honest catch-all
                        log.warning("regen-frame task crashed post=%s: %s", post_id, e)
                        _regen_state[post_id] = {"state": "error",
                                                 "detail": str(e)[:200]}
                    finally:
                        _regen_inflight.pop(post_id, None)

            _regen_task = asyncio.create_task(_run())
            _regen_tasks.add(_regen_task)  # keep a reference (RUF006)
            _regen_task.add_done_callback(_regen_tasks.discard)
            return {"ok": True, "started": True}

        async def _frame_prefix(client, doc, want: int, post_id: int,
                                cache_dir):
            """3.24.1 — the frame prefix cache keyed by POST only.

            Prod probe (3.24.0): keying by the exact fetched length made
            every window run use a different key, so the cache never hit.
            A hit serves when the cached file is AT LEAST `want` bytes (the
            extra tail is harmless); a shorter file re-fetches and
            overwrites."""
            from app.core import media_cache as _mc_fp
            pth = Path(cache_dir) / f"frame-{post_id}.bin"
            try:
                if pth.is_file() and pth.stat().st_size >= want:
                    data = pth.read_bytes()[:want]
                    log.info("frame prefix cache hit post=%s "
                             "(zero network)", post_id)
                    return data, True
            except OSError:
                pass
            data = await _mc_fp.fetch_prefix(client, doc, want,
                                             workers=12)
            if data:
                try:
                    tmp = pth.with_suffix(".part")
                    tmp.write_bytes(data)
                    tmp.replace(pth)
                except OSError as e:
                    log.warning("frame prefix cache write failed post=%s: %s",
                                post_id, e)
            return data, False

        async def _regen_frame_body(post_id: int, p, *,
                                    at_seconds: float | None = None,
                                    window_s: float | None = None,
                                    count: int = 1):
            from app.core import frames
            try:
                # Real generation needs the video file. In the local fixture we
                # accept an injected frame generator so the flow is testable; in
                # production the video is downloaded through the (2026-12-11
                # fixed) message-based cache and the frame is extracted with
                # ffmpeg at a sampled timestamp.
                gen = globals().get("_frame_gen_for_test")
                res = None
                # 3.16.0 (owner: «перегенерация … должна быть мгновенной»,
                # «достаточно только одного кадра»): OFFLINE fast path —
                # rotate through the frame pool extracted at intake (the
                # video was downloaded ONCE for its first frame anyway).
                # ZERO network I/O — no MTProxy download at all.
                if (gen is None and at_seconds is None and not window_s
                        and count <= 1 and frame_dir is not None):
                    import os as _os
                    _moments = [m for m in frames.load_pool(frame_dir, p.id)
                                if isinstance(m, dict) and m.get("path")
                                and _os.path.exists(str(m.get("path")))]
                    if _moments:
                        # rotate by moment order (p0 -> p1 -> p2 -> p0),
                        # never ping-pong back to the same one
                        _ordered = sorted(
                            _moments,
                            key=lambda m: float(m.get("at_seconds") or 0))
                        _cur = next(
                            (i for i, m in enumerate(_ordered)
                             if str(m["path"]) == str(p.frame_path)), -1)
                        _pick = _ordered[(_cur + 1) % len(_ordered)]
                        res = frames.FrameResult(
                            path=str(_pick["path"]), width=0, height=0,
                            at_seconds=float(_pick.get("at_seconds") or 0.0))
                        log.info("frame regen fast path post=%s at=%.2fs "
                                 "(pool, no download)", post_id, res.at_seconds)
                if res is not None:
                    pass
                elif gen is not None:
                    res = gen(str(p.origin_msg_id), p.id, frame_dir or "./data/frames")
                else:
                    if tg_client is None or frame_dir is None:
                        raise frames.FrameError("frame generation unavailable")
                    item = next((it for it in p.items if it["pos"] == 1), None)
                    if item is None or not item.get("file_id"):
                        raise frames.FrameError("no downloadable video for this post")
                    # T5.2: resolve through the account that can see the source.
                    # Both names are used below (SourceGone is caught under
                    # each alias in different blocks); keep both imports.
                    from app.core import media_cache
                    from app.core import media_cache as _mc_regen
                    try:
                        _client, _m, _tried = await _resolve_media(
                            p, item.get("origin_msg_id") or p.origin_msg_id)
                    except _mc_regen.SourceGone:
                        raise frames.FrameError(
                            "source video was deleted in Telegram") from None
                    if _client is None:
                        reasons = "; ".join(f"account {a}: {r}" for a, r in _tried)
                        raise frames.FrameError(
                            f"video not resolvable via any account ({reasons})")
                    cache_dir = Path(frame_dir).parent / "media-cache"
                    # 3.15.7 (owner: «Новый кадр — постоянно какая-то ошибка»):
                    # the byte transfer goes through MTProxy and a single
                    # transient failure used to fail the WHOLE generation.
                    # A download is a read-only, idempotent operation -> one
                    # retry on DownloadFailed (never on SourceGone, which is
                    # permanent). Each attempt still leaves no .part behind.
                    # 3.16.2 (owner: «как при перемотке — грузить только
                    # нужный кусок»): upload.getFile(offset, limit) IS a real
                    # MTProto range fetch (the official player seeks this
                    # way; prod-verified: ffmpeg extracts a frame from a
                    # prefix alone). A NEW frame at moment T needs only the
                    # file bytes from 0 up to ~T/duration — 5-25x fewer
                    # bytes than the whole file on large videos.
                    try:
                        _doc = (getattr(_m, "video", None)
                                or getattr(_m, "document", None))
                        # 3.23.0 (owner: the seconds area marks the region
                        # around the CURRENT frame — backward and forward,
                        # n seconds TOTAL; "create n frames at once at equal
                        # spacing"): ONE prefix fetch covers the whole
                        # window, ffmpeg extracts every moment locally and
                        # the pool is MERGED (old frames never disappear
                        # from the gallery).
                        if _doc is not None and ((window_s not in (None, 0))
                                                 or count > 1):
                            try:
                                _center = at_seconds
                                if _center is None and frame_dir is not None:
                                    for _pm in frames.load_pool(frame_dir,
                                                                p.id):
                                        if (isinstance(_pm, dict)
                                                and str(_pm.get("path"))
                                                == str(p.frame_path)):
                                            _center = float(
                                                _pm.get("at_seconds") or 0.0)
                                            break
                                _wdur = None
                                for _a in (getattr(_doc, "attributes", None)
                                           or []):
                                    _d = getattr(_a, "duration", None)
                                    if _d:
                                        _wdur = _d
                                _wmom = frames.window_moments(
                                    _center or 0.0, window_s, count, _wdur)
                                _wplan = frames.prefix_plan(
                                    int(getattr(_doc, "size", 0) or 0),
                                    _wdur, max(_wmom))
                                if _wplan is not None:
                                    _wwant, _wat = _wplan
                                    _wc = (Path(frame_dir).parent
                                           / "media-cache")
                                    _wc.mkdir(parents=True, exist_ok=True)
                                    # 3.24.1: post-stable cache key (see
                                    # _frame_prefix) — repeating the window
                                    # regeneration is zero network.
                                    _wpb, _wcached = await _frame_prefix(
                                        _client, _doc, _wwant, post_id, _wc)
                                    if _wpb and len(_wpb) >= (1 << 19):
                                        _wv = _wc / f"{post_id}-prefix.mp4"
                                        _wv.write_bytes(_wpb)
                                        try:
                                            import re as _wre
                                            _wused = set()
                                            for _wf in Path(frame_dir).glob(
                                                    f"frame-{post_id}-p*.jpg"):
                                                _wm = _wre.fullmatch(
                                                    rf"frame-{post_id}"
                                                    rf"-p(\d+)\.jpg",
                                                    _wf.name)
                                                if _wm:
                                                    _wused.add(
                                                        int(_wm.group(1)))
                                            _wslot = 0
                                            while _wslot in _wused:
                                                _wslot += 1
                                            _wres = []
                                            for _wmom2 in _wmom:
                                                _wres.append(frames.extract_frame(
                                                    str(_wv),
                                                    out_dir=str(frame_dir),
                                                    post_id=post_id,
                                                    at_seconds=_wmom2,
                                                    final_name=(
                                                        f"frame-{post_id}"
                                                        f"-p{_wslot}.jpg")))
                                                _wslot += 1
                                            _wold = [
                                                _x for _x in frames.load_pool(
                                                    frame_dir, p.id)
                                                if isinstance(_x, dict)
                                                and _x.get("path")]
                                            _wnow = [
                                                {"path": _r.path,
                                                 "at_seconds": _r.at_seconds}
                                                for _r in _wres]
                                            _wall = sorted(
                                                _wold + _wnow,
                                                key=lambda _x: float(
                                                    _x.get("at_seconds") or 0))
                                            _wdd = []
                                            for _x in _wall:
                                                if any(
                                                    abs(float(_x.get(
                                                        "at_seconds") or 0)
                                                        - float(_y.get(
                                                            "at_seconds")
                                                        or 0)) < 0.3
                                                    for _y in _wdd):
                                                    continue
                                                _wdd.append(_x)
                                            import json as _wjson
                                            frames.pool_path(
                                                frame_dir, post_id
                                            ).write_text(
                                                _wjson.dumps(
                                                    {"moments": _wdd,
                                                     "partial": True},
                                                    ensure_ascii=False),
                                                encoding="utf-8")
                                            _wcur = min(
                                                _wmom,
                                                key=lambda _z: abs(
                                                    _z - float(_center or 0)))
                                            res = next(
                                                _r for _r in _wres
                                                if abs(_r.at_seconds
                                                       - _wcur) < 0.001)
                                            log.info(
                                                "frame window regen "
                                                "post=%s: %d frames around "
                                                "%.1fs (window=%ss)",
                                                post_id, len(_wres),
                                                float(_center or 0), window_s)
                                        finally:
                                            try:
                                                _wv.unlink()
                                            except OSError:
                                                pass
                            except Exception as _we:
                                log.warning("window regen post=%s: %s: %s",
                                            post_id, type(_we).__name__, _we)
                        if _doc is not None and res is None:
                            _dur = None
                            for _a in (getattr(_doc, "attributes", None) or []):
                                _d = getattr(_a, "duration", None)
                                if _d:
                                    _dur = _d
                            _plan = frames.prefix_plan(
                                int(getattr(_doc, "size", 0) or 0),
                                _dur, at_seconds)
                            if _plan is not None:
                                _want, _at = _plan
                                _pcache = (Path(frame_dir).parent
                                           / "media-cache")
                                _pcache.mkdir(parents=True, exist_ok=True)
                                _pbytes, _pcached = await _frame_prefix(
                                    _client, _doc, _want, post_id, _pcache)
                                if _pbytes and len(_pbytes) >= (1 << 19):
                                    _pv = _pcache / f"{post_id}-prefix.mp4"
                                    _pv.write_bytes(_pbytes)
                                    try:
                                        res = await asyncio.to_thread(
                                            frames.extract_frame, str(_pv),
                                            out_dir=str(frame_dir),
                                            post_id=p.id, at_seconds=_at)
                                        log.info("frame regen post=%s via "
                                                 "PREFIX %d bytes at %.1fs "
                                                 "(no full download)",
                                                 post_id, len(_pbytes), _at)
                                    finally:
                                        # 3.19.0 (owner: «пересоздание кадра
                                        # идёт очень долго»): the prefix file
                                        # is right here — build whatever pool
                                        # moments it covers (best effort) so
                                        # later «Новый кадр» switches become
                                        # offline-instant without a download.
                                        # 3.21.0: `total=_at` — the moments
                                        # must live WITHIN the fetched bytes;
                                        # the prefix metadata still claims the
                                        # full clip length, and 0.5/0.8 of it
                                        # are far beyond the prefix (prod:
                                        # «no pool moments could be extracted»).
                                        if _at >= frames._MIN_POOL_COVER_S:
                                            try:
                                                await asyncio.to_thread(
                                                    frames.extract_pool,
                                                    str(_pv),
                                                    out_dir=str(frame_dir),
                                                    post_id=post_id,
                                                    total=_at)
                                            except Exception as _pe:
                                                log.warning(
                                                    "frame pool (prefix) post=%s: %s",
                                                    post_id, _pe)
                                        try:
                                            _pv.unlink()
                                        except OSError:
                                            pass
                    except Exception as e:
                        log.warning("prefix regen post=%s: %s: %s",
                                    post_id, type(e).__name__, e)
                    if res is None:
                        vpath = None
                        for _attempt in (1, 2):
                            try:
                                vpath = await media_cache.get_or_download(
                                    _client, item["file_id"], cache_dir,
                                    key=f"{post_id}-1", media_type=item["media_type"],
                                    origin_chat=p.origin_chat,
                                    origin_msg_id=(item.get("origin_msg_id")
                                                   or p.origin_msg_id))
                                break
                            except media_cache.SourceGone:
                                raise frames.FrameError(
                                    "source video was deleted in Telegram") from None
                            except media_cache.DownloadFailed as e:
                                if _attempt == 1:
                                    log.warning("frame regen download attempt 1 "
                                                "failed post=%s: %s — retrying",
                                                post_id, e)
                                    await asyncio.sleep(2)
                                    continue
                                raise frames.FrameError(
                                    f"video download failed: {e}") from None
                        if vpath is None:
                            raise frames.FrameError(
                                "video file not available in this context")
                        # avoid re-picking nearly the same moment as the last
                        # regeneration in this process (owner: «будто бы такой
                        # же») — the previous at_seconds is remembered.
                        _avoid = (_regen_state.get(post_id) or {}).get("at_seconds")                         if at_seconds is None else None
                        res = await asyncio.to_thread(frames.regenerate_frame,
                                                      str(vpath),
                                                      out_dir=str(frame_dir),
                                                      post_id=p.id,
                                                      at_seconds=at_seconds,
                                                      avoid_seconds=_avoid)
                        # 3.16.0: the video is here anyway — build the pool so
                        # the NEXT regeneration of this post is offline-instant
                        # (posts captured before 3.16.0 have no pool yet).
                        if at_seconds is None and frame_dir is not None:
                            try:
                                await asyncio.to_thread(
                                    frames.extract_pool, str(vpath),
                                    out_dir=str(frame_dir), post_id=post_id)
                            except Exception as e:
                                log.warning("frame pool (regen) post=%s: %s",
                                            post_id, e)
                post_store.set_frame(post_id, str(res.path), source="manual")
                out = {"ok": True, "frame": str(res.path),
                       "at_seconds": res.at_seconds}
                # 3.15.5 owner batch: a regenerated frame must reach the
                # PUBLISHED post («в том числе и при пересоздании нового
                # кадра»). Telegram cannot swap a video's thumbnail in place,
                # so the delivered album is RE-PUBLISHED (send new -> delete
                # old -> repoint the queue row). A failure NEVER breaks the
                # local frame; the honest state is reported instead.
                out["published_updated"] = False
                out["publish_note"] = None
                try:
                    pub = (queue.publication_for(p.source_id, p.origin_msg_id)
                           if queue is not None else None)
                except Exception:
                    pub = None
                if pub and pub.get("delivered_msg_id"):
                    try:
                        cl = (account_manager.client_for(None)
                              if account_manager is not None else None)
                        if cl is None:
                            cl = tg_client
                        if cl is None:
                            out["publish_note"] = (
                                "клиент доставки недоступен — опубликованный "
                                "пост не обновлён")
                        else:
                            dest = pub.get("destination") or target_chat
                            src_msg = None
                            try:
                                # 3.15.7 (owner: редактирование и новый кадр
                                # не доходят до опубликованного поста):
                                # Telethon returns a SINGLE Message for
                                # ids=<int>; the old code indexed it as
                                # msgs[0] -> TypeError (swallowed) ->
                                # «исходное видео недоступно» on EVERY
                                # re-publish. Ask for a list and tolerate
                                # both shapes.
                                msgs = await cl.get_messages(
                                    p.origin_chat, ids=[p.origin_msg_id])
                                if isinstance(msgs, (list, tuple)):
                                    src_msg = msgs[0] if msgs else None
                                else:
                                    src_msg = msgs
                            except Exception as exc:
                                log.warning("frame re-publish source fetch "
                                            "failed post=%s: %s", post_id, exc)
                                src_msg = None
                            media_src = getattr(src_msg, "media", None)
                            # 3.16.4: the in-place edit below needs ONLY the
                            # delivered album messages + the local frame file,
                            # NOT the source video — so the old hard gate on
                            # media_src moved AFTER the edit attempt (a
                            # transient source-fetch failure must not block an
                            # otherwise possible in-place update).
                            if True:  # kept for a small, reviewable diff
                                from app.core.processor import _sent_msg_ids
                                from app.core.rich_text import to_telegram_html as _rt
                                # 3.15.7: re-publish with the CURRENT caption,
                                # rendered exactly like the preview/send path
                                # (rules or the operator's mode/template) —
                                # an edit made while the frame was generating
                                # must land, and a template must never be
                                # lost on the re-published copy.
                                p_now = post_store.get(post_id) or p
                                cap = _delivered_caption_text(
                                    p_now, database, source_cache, rule_resolver)
                                import json as _json_old
                                try:
                                    old_ids = _json_old.loads(
                                        pub.get("delivered_msg_ids") or "[]")
                                    if not isinstance(old_ids, list) or not old_ids:
                                        old_ids = [pub["delivered_msg_id"]]
                                except (ValueError, TypeError):
                                    old_ids = [pub["delivered_msg_id"]]
                                # 3.16.4 (owner: «в тг есть возможность менять
                                # медиа без удаления сообщения» — ПРОВЕРЕНО на
                                # проде, Saved Messages: messages.editMessage C new file
                                # новым файлом keeps the SAME message id).
                                # The album's IMAGE message is edited IN
                                # PLACE: no delete, no re-send, the channel
                                # link and the message id stay stable. The
                                # video message in the album is untouched.
                                # Delete+send remains ONLY as the fallback
                                # when Telegram refuses (no image message,
                                # permission error, ...).
                                from telethon.errors import MessageNotModifiedError as _MNME
                                edited = False
                                edit_err = None
                                try:
                                    olds = await cl.get_messages(
                                        dest, ids=[int(o) for o in old_ids])
                                except Exception as exc:
                                    olds = None
                                    edit_err = str(exc)[:100]
                                olist = []
                                if isinstance(olds, (list, tuple)):
                                    olist = [m for m in olds if m is not None]
                                elif olds is not None:
                                    olist = [olds]
                                for om in olist:
                                    if getattr(om, "photo", None) is None:
                                        continue
                                    try:
                                        # edit_message() takes text=, NOT
                                        # caption= (prod TypeError 28.12:
                                        # "unexpected keyword 'caption'" forced
                                        # the delete+re-send fallback).
                                        await om.edit(
                                            file=str(res.path),
                                            text=_rt(cap) if cap else None,
                                            parse_mode="HTML" if cap else None)
                                        edited = True
                                    except _MNME:
                                        edited = True  # content identical
                                    except Exception as ee:
                                        edit_err = str(ee)[:100]
                                    break
                                if edited:
                                    out["published_updated"] = True
                                    out["publish_note"] = None
                                    log.info("frame re-publish post=%s via "
                                             "EDIT-IN-PLACE (no delete/"
                                             "re-send)", post_id)
                                    if out.get("published_updated"):
                                        return out
                                if not edited and media_src is None:
                                    out["publish_note"] = (
                                        "исходное видео недоступно в Telegram "
                                        "— опубликованный пост не обновлён")
                                    return out
                                new_msgs = await cl.send_file(
                                    dest, [str(res.path), media_src],
                                    caption=_rt(cap) if cap else cap,
                                    parse_mode="HTML" if cap else None)
                                new_ids = _sent_msg_ids(new_msgs)
                                # Fallback path (Telegram refused the edit,
                                # e.g. no image message in the album):
                                # delete the old published message(s), best
                                # effort — a leftover old copy is cosmetic and
                                # reported, never fatal. old_ids was computed
                                # above, before the edit attempt.
                                if edit_err:
                                    out["publish_note"] = (
                                        "правка медиа отклонена Telegram ("
                                        f"{edit_err}) — копия переслана")
                                deleted = 0
                                for oid in old_ids:
                                    try:
                                        await cl.delete_messages(dest, int(oid))
                                        deleted += 1
                                    except Exception:
                                        pass
                                if queue is not None and new_ids:
                                    queue.repoint_delivery(
                                        p.source_id, p.origin_msg_id,
                                        destination=dest,
                                        delivered_msg_id=new_ids[0],
                                        msg_ids=new_ids)
                                out["published_updated"] = True
                                if deleted < len(old_ids):
                                    out["publish_note"] = (
                                        "кадр обновлён; старая копия удалена не "
                                        "полностью — удалите её вручную")
                    except Exception as exc:
                        log.warning("frame re-publish failed post=%s: %s",
                                    post_id, exc)
                        out["published_updated"] = False
                        out["publish_note"] = (
                            "кадр обновлён локально, опубликованный пост не "
                            f"обновился: {str(exc)[:120]}")
                return out
            except frames.FrameError as e:
                # Previous frame (if any) is preserved; report a clear error.
                raise HTTPException(status_code=502, detail=f"frame: {e}") from None

        # ---- 3.17.0: fully-local ASR description (TinyASR) ----------------
        # Owner (28.12): «генерация краткого описания/названия должна
        # происходить полностью локально». SPEECH-TO-TEXT ONLY — the model
        # hears the audio track, it does not look at the picture (honest by
        # design). The result is stored in settings as `desc:<post_id>` and
        # prepended as the FIRST caption block on publish/edit renders.
        _describe_state: dict[int, dict] = {}
        _describe_tasks: set = set()

        def _desc_text(post_id: int) -> str:
            try:
                return (database.get_setting("desc:" + str(post_id))
                        or "").strip()
            except Exception:
                return ""

        async def _describe_body(post_id: int, p, fast: bool = False) -> str:
            """Extract 16 kHz mono PCM and transcribe it locally.

            3.22.0 (owner wants AUDIO ONLY, no full download):
            MTProto has NO audio-only API, but the same range fetch the
            player seeks with (``fetch_prefix``) covers the FIRST minutes of
            the clip in a couple of MB — the speech there is usually the
            gist. `fast` transcribes just that prefix (no whole-file
            download); `full` downloads once via the media cache. Blocking
            parts run in threads. Raises RuntimeError with an honest reason."""
            import subprocess

            from app.core import asr as _asr
            from app.core import frames as _frames
            from app.core import media_cache as _mc_d
            # test seam (same pattern as _frame_gen_for_test)
            fake = globals().get("_describe_asr_for_test")
            if fake is not None:
                out = fake(p)
                return str(out) if out is not None else ""
            if not _asr.available():
                raise _asr.AsrUnavailable(
                    "tinyasr lib/models not installed on this host")
            item = next((it for it in p.items if it["pos"] == 1), None)
            if item is None or not item.get("file_id"):
                raise RuntimeError("для описания нужно видео")
            if tg_client is None or frame_dir is None:
                raise RuntimeError("медиа-конвейер недоступен")
            client, _m, _tried = await _resolve_media(
                p, item.get("origin_msg_id") or p.origin_msg_id)
            if client is None:
                raise RuntimeError("видео недоступно ни через один аккаунт")
            cache_dir = Path(frame_dir).parent / "media-cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_fast = None
            vpath = None
            # 3.22.0 fast mode: a few MB from the START of the file — the
            # audio of the first minutes is usually the point of the video.
            if fast:
                _dv = (getattr(_m, "video", None)
                       or getattr(_m, "document", None))
                if _dv is not None:
                    _describe_state[post_id]["stage"] = "prefix"
                    # 3.22.3 (owner: "чтобы не грузить каждый раз видео"):
                    # the prefix is cached on disk keyed by post id — a
                    # repeated fast description never touches the network.
                    _fdur = None
                    for _fa in (getattr(_dv, "attributes", None) or []):
                        _fd = getattr(_fa, "duration", None)
                        if _fd:
                            _fdur = _fd
                    _flen = _frames.fast_prefix_bytes(
                        getattr(_dv, "size", 0), _fdur)
                    _pb, _pcached = await _mc_d.fetch_prefix_cached(
                        client, _dv, _flen,
                        cache_dir, key=f"desc-{post_id}", workers=12)
                    if _pcached:
                        log.info("asr fast post=%s: prefix cache hit "
                                 "(zero network)", post_id)
                    if _pb and len(_pb) >= (1 << 19):
                        tmp_fast = cache_dir / f"{post_id}-fast.mp4"
                        tmp_fast.write_bytes(_pb)
                        vpath = tmp_fast
                        log.info("asr fast post=%s: %d bytes prefix "
                                 "(no full download)", post_id, len(_pb))
                    else:
                        log.warning("asr fast post=%s: prefix unusable "
                                    "(%s bytes) — full download instead",
                                    post_id, len(_pb or b""))
            if vpath is None:
                # 3.21.0 (owner: «очень долго длится расшифровка»):
                # the HONEST stage — on a cold cache the slow part is the
                # one-time media download through MTProxy, not the ASR.
                _describe_state[post_id]["stage"] = "downloading"
                vpath = await _mc_d.get_or_download(
                    client, item["file_id"], cache_dir,
                    key=f"{post_id}-1", media_type=item["media_type"],
                    origin_chat=p.origin_chat,
                    origin_msg_id=(item.get("origin_msg_id") or p.origin_msg_id))
            ff = _frames.find_ffmpeg()
            if not ff:
                if tmp_fast is not None:
                    try:
                        tmp_fast.unlink()
                    except OSError:
                        pass
                raise RuntimeError("ffmpeg не найден на сервере")
            _describe_state[post_id]["stage"] = "extracting"
            ext_fake = globals().get("_describe_extract_pcm_for_test")

            def _extract(path=None) -> bytes:
                pth = str(path or vpath)
                if ext_fake is not None:
                    return ext_fake(pth)
                r = subprocess.run(
                    [ff, "-v", "error", "-i", pth,
                     "-vn", "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
                    capture_output=True)
                if r.returncode != 0:
                    err = (r.stderr or b"").decode("utf-8", "replace").strip()
                    # 3.22.0 (prod probe, post 2225): some clips have NO
                    # audio track at all — that is an honest EMPTY result,
                    # not a pipeline failure.
                    if ("does not contain any stream" in err
                            or "Output file #0" in err):
                        return b""
                    raise RuntimeError(
                        ("ffmpeg audio extraction failed: " + err[-160:]).strip())
                return r.stdout

            try:
                pcm = await asyncio.to_thread(_extract)
            finally:
                # the fast prefix is a scratch file — never keep gigabytes
                if tmp_fast is not None:
                    try:
                        tmp_fast.unlink()
                    except OSError:
                        pass
            if len(pcm) < 16000:
                text = ""
            else:
                _describe_state[post_id]["stage"] = "transcribing"
                title = (getattr(p, "caption", "") or "")[:200]
                text = await asyncio.to_thread(
                    _asr.transcribe, pcm, lang="ru", title=title or None)
            # '' is an honest outcome: no speech recognised (music/noise).
            if text or not fast or _dv is None:
                return text or ""
            # 3.26.0 (owner: «в начале видео вообще редко говорят — ищи
            # звук, не скачивая видео»): the leading minutes can be silence
            # or music. MTProto has NO audio-only API (re-verified) — but
            # upload.getFile accepts an ARBITRARY byte offset, so instead of
            # giving up after the (often silent) beginning we probe TWO
            # deeper windows (33% and 66% of the file). Each probe is a
            # range fetch, never a full download, and is cached on disk.
            _dsize = int(getattr(_dv, "size", 0) or 0)
            for _tag, _off in (("w33", _dsize // 3), ("w66", (_dsize * 2) // 3)):
                _off &= ~1023
                if _off <= 0 or _dsize - _off < (1 << 19):
                    continue
                _flen2 = max(1 << 21, min(_flen, _dsize - _off))
                _describe_state[post_id]["stage"] = "prefix"
                log.info("asr fast post=%s: probing window %s at offset %d",
                         post_id, _tag, _off)
                _pb2, _pc2 = await _mc_d.fetch_prefix_cached(
                    client, _dv, _flen2, cache_dir,
                    key=f"desc-{post_id}-{_tag}", offset=_off, workers=12)
                if not _pb2 or len(_pb2) < (1 << 19):
                    continue
                tmp2 = cache_dir / f"{post_id}-fast.mp4"
                try:
                    tmp2.write_bytes(_pb2)
                    pcm2 = await asyncio.to_thread(_extract, tmp2)
                finally:
                    try:
                        tmp2.unlink()
                    except OSError:
                        pass
                if len(pcm2) < 16000:
                    continue
                _describe_state[post_id]["stage"] = "transcribing"
                text = await asyncio.to_thread(
                    _asr.transcribe, pcm2, lang="ru",
                    title=(getattr(p, "caption", "") or "")[:200] or None)
                if text:
                    log.info("asr fast post=%s: speech found in window %s",
                             post_id, _tag)
                    return text
            return ""

        @app.get("/api/posts/{post_id}/describe-status",
                 dependencies=[Depends(auth_dep)])
        def describe_status(post_id: int):
            from app.core import asr as _asr
            st = _describe_state.get(post_id) or {}
            saved = _desc_text(post_id)
            try:
                saved_mode = database.get_setting(
                    "descmode:" + str(post_id)) or ""
            except Exception:
                saved_mode = ""
            return {
                "ok": True,
                "state": st.get("state") or ("done" if saved else "none"),
                "description": st.get("description") or saved,
                "error": st.get("error"),
                "available": bool(_asr.available()),
                "stage": st.get("stage") or "",
                # 3.22.0: which mode produced the current/last description
                # (an EMPTY honest description is still a description — the
                # mode fallback must not be gated on its truthiness)
                "mode": st.get("mode") or saved_mode,
            }

        @app.post("/api/posts/{post_id}/describe", dependencies=[Depends(auth_dep)])
        async def describe_post(post_id: int, request: Request):
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            st = _describe_state.get(post_id) or {}
            if st.get("state") == "running":
                return {"ok": True, "state": "running"}
            # 3.22.0: {"mode": "fast"} transcribes only the audio of the
            # FIRST minutes (a few-MB prefix, no whole-file download).
            mode = "full"
            try:
                _body = await request.json()
                if isinstance(_body, dict) and _body.get("mode") == "fast":
                    mode = "fast"
            except Exception:
                pass
            _describe_state[post_id] = {"state": "running", "mode": mode}

            async def _run():
                try:
                    desc = await _describe_body(post_id, p,
                                                fast=(mode == "fast"))
                    try:
                        existing = ""
                        try:
                            existing = (database.get_setting(
                                "desc:" + str(post_id)) or "")
                        except Exception:
                            existing = ""
                        if mode == "fast" and not desc and existing:
                            # 3.22.2 (prod probe: post 2166) — a fast
                            # (first-minutes) run must NEVER clobber a
                            # previously captured full description with an
                            # empty result: the speech may start later.
                            _describe_state[post_id] = {
                                "state": "done", "description": existing,
                                "mode": "full"}
                            log.info("asr fast post=%s: empty result kept "
                                     "the saved description", post_id)
                        else:
                            database.set_setting(
                                "desc:" + str(post_id), desc)
                            database.set_setting(
                                "descmode:" + str(post_id), mode)
                    except Exception:
                        pass
                    _describe_state[post_id] = {"state": "done",
                                                "description": desc}
                    log.info("asr describe done post=%s len=%d", post_id,
                             len(desc))
                except Exception as e:
                    from app.core import asr as _asr_e
                    msg = (f"локальная нейросеть недоступна: {e}"
                           if isinstance(e, _asr_e.AsrUnavailable)
                           else str(e))
                    log.warning("asr describe failed post=%s: %s", post_id, e)
                    _describe_state[post_id] = {"state": "error",
                                                "error": msg[:200]}

            t = asyncio.create_task(_run())
            _describe_tasks.add(t)
            t.add_done_callback(_describe_tasks.discard)
            return {"ok": True, "state": "running"}

        # ---- 3.18.0 frame gallery (owner: «просмотр/выбор всех уже
        # сгенерированных кадров и их удаление»). The POOL extracted at
        # intake (frame-<id>-p<k>.jpg + sidecar) is the gallery source; the
        # current frame is whichever path posts.frame_path points at.
        @app.get("/api/posts/{post_id}/frames", dependencies=[Depends(auth_dep)])
        def list_frames(post_id: int):
            from app.core import frames as _fr
            if frame_dir is None or post_store is None:
                raise HTTPException(status_code=503,
                                    detail="frames unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            cur = Path(str(p.frame_path)).name if p.frame_path else ""
            out = []
            seen = set()
            for m in _fr.load_pool(frame_dir, post_id):
                if not isinstance(m, dict) or not m.get("path"):
                    continue
                fp = _safe_under(Path(frame_dir), Path(str(m["path"])))
                if fp is None:
                    continue
                seen.add(fp.name)
                out.append({"name": fp.name,
                            "at_seconds": m.get("at_seconds"),
                            "current": fp.name == cur})
            # 3.19.0 (owner: «не вижу галерею»): the CURRENT frame file of
            # posts captured before the pool existed (frame-<id>.jpg without
            # a sidecar) must appear too — the gallery is never empty for a
            # video that has a frame.
            if p.frame_path:
                auto = _safe_pool_frame(frame_dir, post_id, cur or "")
                if auto is not None and auto.name not in seen:
                    out.append({"name": auto.name, "at_seconds": None,
                                "current": True})
            return {"ok": True, "count": len(out), "frames": out}

        class FrameSelectIn(BaseModel):
            name: str = Field(min_length=1, max_length=120)

        @app.post("/api/posts/{post_id}/frames/select",
                  dependencies=[Depends(auth_dep)])
        def select_frame(post_id: int, r: FrameSelectIn):
            if frame_dir is None or post_store is None:
                raise HTTPException(status_code=503,
                                    detail="frames unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            fp = _safe_pool_frame(frame_dir, post_id, r.name)
            if fp is None:
                raise HTTPException(
                    status_code=400,
                    detail="такого кадра нет (только кадр-слоты этого поста)")
            post_store.set_frame(post_id, str(fp), source="manual")
            log.info("frame selected post=%s frame=%s", post_id, fp.name)
            return {"ok": True, "name": fp.name}

        @app.delete("/api/posts/{post_id}/frames/{name}",
                    dependencies=[Depends(auth_dep)])
        def delete_frame(post_id: int, name: str):
            import json as _json

            from app.core import frames as _fr
            if frame_dir is None or post_store is None:
                raise HTTPException(status_code=503,
                                    detail="frames unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            fp = _safe_pool_frame(frame_dir, post_id, name, pool_only=True)
            if fp is None:
                raise HTTPException(
                    status_code=400,
                    detail="можно удалять только кадр-слот этого поста")
            cur = Path(str(p.frame_path)).name if p.frame_path else ""
            if name == cur:
                raise HTTPException(
                    status_code=409,
                    detail="это текущий кадр — сначала выберите другой")
            try:
                fp.unlink()
            except OSError as e:
                raise HTTPException(status_code=500,
                                    detail=f"не удалось удалить: {e}") from None
            # keep the sidecar in sync (the deleted moment must not resurface)
            try:
                sp = _fr.pool_path(frame_dir, post_id)
                blob = _json.loads(sp.read_text(encoding="utf-8"))
                blob["moments"] = [m for m in (blob.get("moments") or [])
                                   if str((m or {}).get("path", "")) != str(fp)]
                sp.write_text(_json.dumps(blob, ensure_ascii=False),
                              encoding="utf-8")
            except Exception as e:
                log.warning("pool sidecar sync post=%s: %s", post_id, e)
            log.info("frame deleted post=%s frame=%s", post_id, name)
            return {"ok": True, "deleted": name}

        # 3.7.5: frames are private media -- same access gate as the data API
        # (valid initData + allow-list + grant when the gate is on).
        @app.get("/api/frames/{name}", dependencies=[Depends(auth_dep)])
        def frame_file(name: str):
            if frame_dir is None:
                raise HTTPException(status_code=404, detail="frames unavailable")
            from fastapi.responses import FileResponse
            f = _safe_under(Path(frame_dir), Path(frame_dir) / name)
            if f is None or f.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                raise HTTPException(status_code=404, detail="frame not found")
            return FileResponse(str(f), media_type="image/jpeg",
                                headers=_media_headers())

        # Short-lived streaming ticket for a post item (2026-12-11). A native
        # <video src> cannot send X-Init-Data, so an authorized caller asks for
        # a ticket bound to this (post, pos) with a 15-minute TTL; the media
        # route then serves the bytes with HTTP Range support (206) for native
        # progressive playback. The media itself never becomes public.
        @app.post("/api/posts/{post_id}/media-ticket", dependencies=[Depends(auth_dep)])
        async def media_ticket(post_id: int, pos: int = Query(1, ge=1, le=10)):
            if media_ticket_key is None:
                raise HTTPException(status_code=503, detail="media tickets unavailable")
            if post_store is None:
                raise HTTPException(status_code=503, detail="posts unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            item = next((it for it in p.items if it["pos"] == pos), None)
            if item is None:
                raise HTTPException(status_code=404, detail="item not found")
            exp = int(time.time()) + _TICKET_TTL
            return {"exp": exp, "ticket": _ticket_sig(post_id, pos, exp)}

        # Real media for a captured post's item (3.7.1; 3.12.0 = true HTTP
        # Range streaming of the ORIGINAL Telegram file for large media).
        #
        # 3.11.x answered EVERY request with a FULL download into the local
        # media-cache before the first byte (measured: 6.29 MB cold video ->
        # 40.6 s TTFB). 3.12.0 streams the requested Range straight from
        # Telegram (Telethon iter_download, 512 KB chunks): no full file on
        # disk, no full download, first byte after one GetFile chunk.
        #  - video / animation / video_note / document  -> streaming (200/206);
        #  - photo (and unknown-size media)             -> the 3.11.1 path
        #    (bounded full download + FileResponse 206), byte-identical;
        #  - the 3.11.x "serve the JPEG frame instead of the video" shortcut
        #    is GONE: /media always returns real file bytes (frames are a
        #    /thumb asset since 3.11.0); a single video's frame is still
        #    generated in the background after the first access.
        # Honest failures: 410 source deleted, 502 fetch failed, 416 bad
        # range, 404 degenerate item, 401/403 on auth.
        #
        # 3.13.0 T5.2 (FR-11): the media is resolved ACCOUNT-AWARE. Candidate
        # order: the post's capture-time account (post.account_id), then every
        # account that sees the source channel (source_accounts, first_seen),
        # then the primary (id=1). Each candidate re-resolves the message
        # through its OWN client/session — a file_reference is NEVER carried
        # between sessions. The first candidate that can resolve wins; when
        # all fail the error is honest (per-account reasons in the 502
        # detail/log). A post with no secondary data resolves through the
        # primary exactly as in 3.12.0 (regression-tested).

        def _media_candidates(post) -> list[int]:
            cands: list[int] = []
            acc = getattr(post, "account_id", None)
            if acc:
                cands.append(int(acc))
            try:
                for r in database.conn.execute(
                        "SELECT account_id FROM source_accounts "
                        "WHERE channel_id=? ORDER BY first_seen",
                        (post.origin_chat,)).fetchall():
                    cands.append(int(r["account_id"]))
            except Exception:
                pass
            cands.append(1)  # the primary account — always last resort
            out: list[int] = []
            for c in cands:
                if c not in out:
                    out.append(c)
            return out

        # The resolved Message is session-bound (its file_reference belongs to
        # the client that fetched it), so the cache is keyed PER ACCOUNT:
        # (origin_chat, origin_msg_id, account_id) -> (ts, msg).
        _msg_resolve_cache: dict[tuple, tuple[float, object]] = {}

        async def _resolve_message_for(account_id: int, origin_chat: int,
                                       origin_msg_id: int):
            """Resolve the source Message through the given account's client.

            Range-seeking players fire several requests per video; caching
            the Message for 5 min avoids one get_messages RPC per 2 MB range.
            A stale file_reference mid-transfer is still recovered by
            Telethon via msg_data (same path as full downloads)."""
            from app.core import media_cache
            key = (origin_chat, origin_msg_id, account_id)
            now = time.time()
            hit = _msg_resolve_cache.get(key)
            if hit is not None and now - hit[0] < 300:
                return hit[1]
            if account_id == 1:
                client = tg_client
            else:
                client = account_manager.client_for(account_id)
            _rt0 = time.monotonic()
            msg = await media_cache._resolve_message(client, origin_chat,
                                                     origin_msg_id)
            log.info("resolve_message acct=%s msg=%s took %.1fs",
                     account_id, origin_msg_id, time.monotonic() - _rt0)
            if msg is not None:
                if len(_msg_resolve_cache) > 512:
                    _msg_resolve_cache.clear()
                _msg_resolve_cache[key] = (now, msg)
            return msg

        async def _resolve_media(post, origin_msg_id: int):
            """Account-aware resolution (T5.2). Returns (client, msg, tried).

            `tried` = [(account_id, reason)] for every candidate that failed
            — the honest 502 detail. SourceGone propagates (410: the message
            is gone server-side, so it is gone for every account)."""
            from app.core import media_cache
            tried: list[tuple[int, str]] = []
            for cand in _media_candidates(post):
                if cand == 1:
                    if tg_client is None:
                        tried.append((cand, "primary unavailable"))
                        continue
                else:
                    if account_manager is None or account_store is None:
                        tried.append((cand, "accounts unavailable"))
                        continue
                    if account_store.get(cand) is None:
                        tried.append((cand, "removed"))
                        continue
                    try:
                        account_manager.client_for(cand)
                    except RuntimeError as e:
                        tried.append((cand, str(e)))
                        continue
                try:
                    msg = await _resolve_message_for(cand, post.origin_chat,
                                                     origin_msg_id)
                except media_cache.SourceGone:
                    raise
                except media_cache.DownloadFailed as e:
                    cause = e.__cause__ or e
                    tried.append((cand, f"resolve failed ({type(cause).__name__})"))
                    continue
                except Exception as e:
                    tried.append((cand, type(e).__name__))
                    continue
                if msg is not None:
                    client = (tg_client if cand == 1
                              else account_manager.client_for(cand))
                    return client, msg, tried
                tried.append((cand, "unresolvable"))
            return None, None, tried

        @app.get("/api/posts/{post_id}/media")
        async def post_media(request: Request, post_id: int,
                             pos: int = Query(1, ge=1, le=10),
                             exp: int = Query(0), ticket: str = Query(""),
                             x_init_data: str = Header(default="",
                                                       alias="X-Init-Data")):
            # 3.14.2 (task 5): monotonic stage timeline for TTFB diagnosis.
            # Numeric offsets only — never ticket values, headers or bodies.
            t_route = time.perf_counter()
            # 3.14.3: stage names state WHAT is measured (see
            # docs/qa/3.14.3/ttfb-stage-semantics.md): route_entry ->
            # auth_done -> resolve_done -> sem_acquired -> iter_created ->
            # first_await_start -> first_telegram_chunk -> first_yield ->
            # asgi_send (the real first HTTP body byte).
            stages: dict = {"route_entry": 0.0}
            # Auth: valid initData runs the FULL gate (signature + freshness +
            # allow-list + grant — exactly auth_dep); a valid short-lived
            # ticket (issued to an authorized caller) is accepted instead so a
            # native <video src> can stream, including its repeat Range
            # requests within the TTL. Neither -> 401, never public.
            if not (exp and ticket and _ticket_ok(post_id, pos, exp, ticket)):
                if not x_init_data:
                    raise HTTPException(status_code=401, detail="missing init data")
                auth_dep(x_init_data)  # raises 401/403 with the precise reason
            stages["auth_done"] = (time.perf_counter() - t_route) * 1000
            if post_store is None or tg_client is None:
                raise HTTPException(status_code=503, detail="media unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            item = next((it for it in p.items if it["pos"] == pos), None)
            if item is None:
                raise HTTPException(status_code=404, detail="item not found")
            file_id = item.get("file_id")
            if not file_id:
                raise HTTPException(status_code=404, detail="no real media for this item")

            from app.core import media_cache, media_stream

            # T5.2: resolve the source message ACCOUNT-AWARE (capture-time
            # account -> accounts seeing the channel -> primary). The msg is
            # bound to the client that resolved it; the same client serves
            # the bytes below (no file_reference transfer between sessions).
            try:
                client, msg, tried = await _resolve_media(
                    p, item.get("origin_msg_id") or p.origin_msg_id)
            except media_cache.SourceGone as e:
                log.warning("media 410 post=%s pos=%s: %s", post_id, pos, e)
                raise HTTPException(status_code=410,
                                    detail="media source deleted") from None
            stages["resolve_done"] = (time.perf_counter() - t_route) * 1000
            if msg is None:
                reasons = "; ".join(f"account {a}: {r}" for a, r in tried)
                log.warning("media 502 post=%s pos=%s: no account can resolve "
                            "(%s)", post_id, pos, reasons)
                raise HTTPException(
                    status_code=502,
                    detail=f"media not resolvable via any account ({reasons})")

            # First access to a single video (any path) generates its card
            # frame in the background -- keeps the 3.11.x list-card behaviour
            # without ever blocking playback. The frame self-fetch uses the
            # SAME (already resolved) account client.
            if (p.kind == "video" and p.grouped_id is None and pos == 1
                    and not p.frame_path and frame_dir is not None):
                _schedule_frame_generation(post_id, client=client)

            _dc, size = media_stream._file_info(msg)
            streamable = (str(item["media_type"])
                          in ("video", "video_note", "animation", "document"))

            if not (streamable and size):
                # Photo / unknown size: the 3.11.1 bounded full-download +
                # FileResponse path (unchanged, byte-identical behaviour).
                from fastapi.responses import FileResponse as _FR
                cache_dir = Path(frame_dir).parent / "media-cache" if frame_dir else None
                if cache_dir is None:
                    raise HTTPException(status_code=503, detail="media cache unavailable")
                try:
                    path = await media_cache.get_or_download(
                        client, file_id, cache_dir,
                        key=f"{post_id}-{pos}", media_type=item["media_type"],
                        origin_chat=p.origin_chat,
                        origin_msg_id=item.get("origin_msg_id") or p.origin_msg_id)
                except media_cache.SourceGone as e:
                    log.warning("media 410 post=%s pos=%s: %s", post_id, pos, e)
                    raise HTTPException(status_code=410,
                                        detail="media source deleted") from None
                except media_cache.DownloadFailed as e:
                    log.warning("media 502 post=%s pos=%s: %s", post_id, pos, e)
                    raise HTTPException(status_code=502,
                                        detail="media download failed") from None
                if path is None:
                    raise HTTPException(status_code=404, detail="media not downloadable")
                media_cache.touch(path)
                mt = _sniff_media_type(path) or _fallback_media_type(item["media_type"])
                return _FR(str(path), media_type=mt, headers=_media_headers())

            # ---- TRUE STREAMING of the original Telegram file -------------
            from fastapi.responses import Response as _Resp

            mime = _mime_for(item)
            base_headers = {
                **_media_headers(),
                "Accept-Ranges": "bytes",
                "Content-Type": mime,
            }
            try:
                rng = media_stream.parse_range(request.headers.get("range"),
                                               int(size))
            except media_stream.RangeNotSatisfiable:
                log.info("media 416 post=%s pos=%s range=%r size=%s",
                         post_id, pos, request.headers.get("range"), size)
                return _Resp(status_code=416, headers={
                    **base_headers, "Content-Range": f"bytes */{size}"})
            if rng is None:
                status, start, end = 200, 0, int(size) - 1
            else:
                status, start, end = 206, rng[0], rng[1]
            headers = dict(base_headers)
            headers["Content-Length"] = str(end - start + 1)
            if status == 206:
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            if request.method == "HEAD":
                return _Resp(status_code=status, headers=headers)

            # 3.14.0: bounded concurrency — each stream holds one Telethon
            # GetFile transfer (and a DC sender). Wait briefly for a free
            # slot; beyond that an honest 503 (the player retries).
            sem = _get_stream_sem()
            try:
                await asyncio.wait_for(sem.acquire(),
                                       timeout=STREAM_ACQUIRE_TIMEOUT_S)
            # Python 3.11+: asyncio.TimeoutError IS builtin TimeoutError;
            # wait_for raises exactly that (UP041, CI Python 3.12).
            except TimeoutError:
                log.warning("media 503 post=%s pos=%s: stream capacity "
                            "(%d) exhausted", post_id, pos,
                            STREAM_MAX_CONCURRENT)
                raise HTTPException(
                    status_code=503, detail="media stream capacity reached")

            stages["sem_acquired"] = (time.perf_counter() - t_route) * 1000
            t_sem = time.perf_counter()
            t0 = t_sem
            sem_ms = stages["sem_acquired"]

            async def _gen():
                try:
                    async for chunk in media_stream.telegram_range_stream(
                            client, msg, start=start, end=end,
                            file_size=int(size),
                            log_id=f"post={post_id} pos={pos} size={size}",
                            stages=stages, t_route=t_route):
                        yield chunk
                except media_cache.SourceGone as e:
                    log.warning("media stream source gone post=%s pos=%s: %s",
                                post_id, pos, e)
                except media_stream.StreamIncomplete as e:
                    # 3.14.0: the Telegram transfer ended BEFORE the promised
                    # Content-Length. RE-RAISE so the HTTP layer aborts the
                    # connection — a silent stop leaves the player waiting
                    # for bytes that never come (the freeze symptom). The
                    # browser fires a network error and the player recovers
                    # with a fresh Range request.
                    log.warning("media stream INCOMPLETE post=%s pos=%s: %s",
                                post_id, pos, e)
                    raise
                except Exception as e:
                    # already sent; stop the body, log, let the player resume
                    # with a fresh Range request.
                    log.warning("media stream aborted post=%s pos=%s: %s: %s",
                                post_id, pos, type(e).__name__, e)
                else:
                    # first_byte is measured at the ASGI send (asgi_send),
                    # not at generator yield -- the honest HTTP TTFB.
                    _fb = stages.get("asgi_send", stages.get("first_yield"))
                    log.info("media stream COMPLETE post=%s pos=%s bytes=%d "
                             "total=%.0fms first_byte=%.0fms stages=%s",
                             post_id, pos, end - start + 1,
                             (time.perf_counter() - t0) * 1000,
                             ((_fb if _fb is not None else
                               (time.perf_counter() - t_route) * 1000)
                              - sem_ms),
                             _fmt_stages(stages))
                finally:
                    sem.release()

            return TimedStreamingResponse(
                _gen(), status_code=status, headers=headers,
                stages=stages, t_route=t_route, sem_ms=sem_ms,
                log_ctx=(f"post={post_id} pos={pos} size={size} "
                         f"range={start}-{end}"))

        # HEAD variant (probing without the body): identical auth/accounting,
        # zero Telegram fetch (the request never reaches the streaming body).
        @app.head("/api/posts/{post_id}/media", include_in_schema=False)
        async def post_media_head(request: Request, post_id: int,
                                 pos: int = Query(1, ge=1, le=10),
                                 exp: int = Query(0), ticket: str = Query(""),
                                 x_init_data: str = Header(default="",
                                                           alias="X-Init-Data")):
            return await post_media(request, post_id, pos, exp, ticket,
                                    x_init_data)

        # -- 3.11.0: small JPEG thumbnail for list cards -----------------------
        # The 2026-12-12 freeze root cause: list cards fetched FULL-SIZE
        # assets as Blobs (a single cached video is 617 MB). Cards must only
        # ever fetch a small thumbnail. Photos get an on-demand resized JPEG;
        # single videos reuse the generated frame; everything else (videos
        # without a frame, documents, animations) answers 404 and the card
        # keeps its type icon -- the full file is NEVER downloaded for a card.
        @app.get("/api/posts/{post_id}/thumb")
        async def post_thumb(post_id: int, pos: int = Query(1, ge=1, le=10),
                             x_init_data: str = Header(default="",
                                                       alias="X-Init-Data")):
            # Full initData gate only: <img> cards are fetched by JS with the
            # X-Init-Data header, so no ticket variant is needed here.
            if not x_init_data:
                raise HTTPException(status_code=401, detail="missing init data")
            auth_dep(x_init_data)  # raises 401/403 with the precise reason
            if post_store is None or tg_client is None:
                raise HTTPException(status_code=503, detail="media unavailable")
            p = post_store.get(post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            item = next((it for it in p.items if it["pos"] == pos), None)
            if item is None:
                raise HTTPException(status_code=404, detail="item not found")
            # Video card: the generated frame IS the thumbnail (no download).
            if p.kind == "video" and pos == 1 and p.frame_path and frame_dir is not None:
                from fastapi.responses import FileResponse as _FRt
                fp = _safe_under(frame_dir, Path(p.frame_path))
                if fp is not None:
                    # 3.16.3 (owner: «пусть отображается нынешний кадр»):
                    # frames CHANGE on regeneration, so a shared max-age
                    # served the OLD frame from the WebView cache for up to
                    # an hour after «Новый кадр». A frame JPEG is ~20 KB —
                    # no-store is cheap and always shows the CURRENT one.
                    return _FRt(str(fp), media_type="image/jpeg",
                                headers=_media_headers())
                raise HTTPException(status_code=404, detail="no frame available")
            mtype = item.get("media_type") or ""
            if not mtype.startswith("photo"):
                # 3.16.4 (owner: «всё ещё не вижу в посте просмотр кадра»):
                # a frameless video card used to stay an icon FOREVER —
                # auto-generation was scheduled ONLY by /media access, while
                # the card list fetches /thumb. Schedule it HERE too
                # (best effort, idempotent) so simply browsing posts fills
                # the frames in; the frontend retries the 404 once.
                if mtype.startswith("video"):
                    try:
                        _schedule_frame_generation(post_id)
                    except Exception:
                        pass
                # Videos without a frame, documents, animations: icon in the
                # card, never a full download for a thumbnail.
                raise HTTPException(status_code=404, detail="no thumbnail for this item")
            file_id = item.get("file_id")
            if not file_id:
                raise HTTPException(status_code=404, detail="no real media for this item")
            if frame_dir is None:
                raise HTTPException(status_code=503, detail="media cache unavailable")
            cache_dir = Path(frame_dir).parent / "media-cache"
            thumbs_dir = Path(frame_dir).parent / "thumbs"
            from app.core import media_cache, thumbnails
            # T5.2: the photo is downloaded through the account that can see
            # the source (same candidate order as /media).
            try:
                _client, _m, _tried = await _resolve_media(
                    p, item.get("origin_msg_id") or p.origin_msg_id)
            except media_cache.SourceGone as e:
                log.warning("thumb 410 post=%s pos=%s: %s", post_id, pos, e)
                raise HTTPException(status_code=410,
                                    detail="media source deleted") from None
            if _client is None:
                reasons = "; ".join(f"account {a}: {r}" for a, r in _tried)
                log.warning("thumb 502 post=%s pos=%s: no account can resolve "
                            "(%s)", post_id, pos, reasons)
                raise HTTPException(
                    status_code=502,
                    detail=f"media not resolvable via any account ({reasons})")
            try:
                path = await media_cache.get_or_download(
                    _client, file_id, cache_dir,
                    key=f"{post_id}-{pos}", media_type=mtype,
                    origin_chat=p.origin_chat,
                    origin_msg_id=item.get("origin_msg_id") or p.origin_msg_id)
            except media_cache.SourceGone as e:
                log.warning("thumb 410 post=%s pos=%s: %s", post_id, pos, e)
                raise HTTPException(status_code=410,
                                    detail="media source deleted") from None
            except media_cache.DownloadFailed as e:
                log.warning("thumb 502 post=%s pos=%s: %s", post_id, pos, e)
                raise HTTPException(status_code=502,
                                    detail="media download failed") from None
            if path is None:
                raise HTTPException(status_code=404, detail="media not downloadable")
            media_cache.touch(path)
            thumb = await asyncio.to_thread(
                thumbnails.make_thumb, path, f"{post_id}-{pos}", thumbs_dir)
            if thumb is None:
                raise HTTPException(status_code=422, detail="thumbnail unavailable")
            from fastapi.responses import FileResponse as _FRt2
            return _FRt2(str(thumb), media_type="image/jpeg",
                         headers=_thumb_headers())

        # Forward a captured post's original message(s) to a destination
        # channel (3.7.0 content management: "send selected to a channel").
        @app.post("/api/forward-post", dependencies=[Depends(auth_dep)])
        async def forward_post(payload: ForwardPostRequest):
            if post_store is None or tg_client is None:
                raise HTTPException(status_code=503, detail="forwarding unavailable")
            p = post_store.get(payload.post_id)
            if p is None:
                raise HTTPException(status_code=404, detail="post not found")
            if not tg_client.is_connected():
                raise HTTPException(status_code=503, detail="telegram is not connected")
            # FR-08 (3.10.1): a Topic destination is resolved server-side so
            # the client can pick "send to Topic X" without knowing chats.
            reply_to = None
            if payload.dest_topic is not None:
                t = database.get_topic(payload.dest_topic)
                if t is None:
                    raise HTTPException(status_code=404, detail="topic not found")
                if not t.enabled:
                    raise HTTPException(status_code=409, detail="topic is disabled")
                if t.chat_id is None and target_chat is None:
                    raise HTTPException(
                        status_code=400,
                        detail="topic without explicit chat cannot be forwarded")
                payload.dest_channel = t.chat_id or target_chat
                reply_to = t.topic_id
            # 3.13.0 FR-09.3: duplicate protection for manual forwards. The
            # forwarded ledger remembers which destination already got this
            # post (per mode); re-sending is a 409 unless the operator
            # explicitly allows the duplicate. delivery_unknown results are
            # NOT recorded, so a legitimately needed retry is never blocked.
            if not payload.allow_duplicate:
                prev = database.forwarded_exists(
                    payload.dest_channel, reply_to,
                    p.source_id, p.origin_msg_id, payload.mode)
                if prev is not None:
                    raise HTTPException(
                        status_code=409,
                        detail=("post already forwarded to this destination "
                                f"(mode {payload.mode}, delivered msg "
                                f"{prev['delivered_msg_id'] if prev['delivered_msg_id'] is not None else 'n/a'}); "
                                "send allow_duplicate=true to forward anyway"))
            if payload.mode == "custom":
                # T5.2: resolve the source through the account that can see it
                # (primary-only posts -> tg_client, exactly the 3.12.0 path).
                from app.core import media_cache as _mc_cust
                _c, _m, _t = None, None, []
                try:
                    _c, _m, _t = await _resolve_media(p, p.origin_msg_id)
                except _mc_cust.SourceGone:
                    raise HTTPException(status_code=410,
                                        detail="source message deleted") from None
                if _c is None:
                    reasons = "; ".join(f"account {a}: {r}" for a, r in _t)
                    raise HTTPException(
                        status_code=502,
                        detail=f"source not resolvable via any account ({reasons})")
                return await _forward_custom(p, payload.dest_channel, database,
                                             source_cache, tg_client, queue,
                                             reply_to=reply_to,
                                             src_client=_c, frame_dir=frame_dir)
            # Forward the ORIGINAL Telegram message(s) to the destination
            # channel, preserving media, captions and authorship. This is the
            # faithful "переслать" and is the only way to move a photo
            # album without the 10-message-per-forward Telegram limit issue.
            try:
                dest_peer = await tg_client.get_entity(payload.dest_channel)
                # T5.2: the ORIGINAL forward runs through the account that
                # can see the source message (capture-time account ->
                # accounts seeing the channel -> primary), so the faithful
                # forward works for posts captured by secondary accounts too.
                # Primary-only posts resolve through tg_client exactly as
                # before.
                from app.core import media_cache as _mc_fwd
                _fclient, _fmsg, _ftried = None, None, []
                try:
                    _fclient, _fmsg, _ftried = await _resolve_media(
                        p, p.origin_msg_id)
                except _mc_fwd.SourceGone:
                    raise HTTPException(status_code=410,
                                        detail="source message deleted") from None
                if _fclient is None:
                    reasons = "; ".join(f"account {a}: {r}" for a, r in _ftried)
                    raise HTTPException(
                        status_code=502,
                        detail=f"source not resolvable via any account ({reasons})")
                src_peer = await _fclient.get_entity(p.origin_chat)
                forwarded = await _forward_original(_fclient, dest_peer,
                                                    src_peer, p.origin_msg_id,
                                                    reply_to)
            except HTTPException:
                raise
            except Exception as e:
                if _delivery_error_kind(e) == "unknown":
                    # 3.10.1 closeout: make the unknown outcome diagnosable —
                    # log the underlying exception type (no secrets, no media).
                    log.warning(
                        "forward original delivery_unknown post=%s dest=%s: %s: %s",
                        p.id, dest_peer, type(e).__name__, e)
                    # 3.13.0 T8.4: an honest audit row for the UNKNOWN outcome
                    # (the success audit is below; without this one an operator
                    # auditing the trail sees the attempt only in app logs).
                    try:
                        database.audit(
                            "post.forward.unknown",
                            target=f"post {p.id} -> {payload.dest_channel}"
                                   + (f":{reply_to}" if reply_to else ""),
                            detail=f"mode={payload.mode}, "
                                   f"error={type(e).__name__}")
                    except Exception:
                        pass
                    return {"ok": False, "status": "delivery_unknown", "mode": "original",
                            "detail": ("Состояние пересылки неизвестно: сообщение могло уже "
                                       "быть доставлено. Автоповтор не выполняется, чтобы не "
                                       "создавать дубликат — проверьте канал и при необходимости "
                                       "отправьте повторно вручную.")}
                raise HTTPException(status_code=502, detail=f"forward failed: {e}") from None
            # 3.10.1: record the manual send in the audit trail only. The old
            # code enqueued a queue task whose (source_id, tg_msg_id) pointed
            # at the DESTINATION chat + the catalog post id — the worker then
            # re-fetched that bogus message, failed with "message not found"
            # and dead-lettered it: every manual forward polluted the queue.
            try:
                database.audit("post.forward",
                               target=f"post {p.id} -> {payload.dest_channel}"
                                      + (f":{reply_to}" if reply_to else ""),
                               detail=f"mode={payload.mode}, forwarded={len(forwarded)}")
            except Exception:
                pass
            # 3.13.0 FR-09.3: record the SUCCESSFUL manual forward in the
            # ledger (best-effort like the audit — a ledger-write failure must
            # not turn a delivered post into an error).
            try:
                first_id = (getattr(forwarded[0], "id", None)
                            if forwarded else None)
                database.record_forwarded(
                    payload.dest_channel, reply_to, p.source_id,
                    p.origin_msg_id, payload.mode, delivered_msg_id=first_id)
            except Exception:
                log.exception("forward ledger write failed (post=%s)", p.id)
            return {"ok": True, "mode": "original",
                    "forwarded": len(forwarded) if forwarded else 1,
                    "topic_id": reply_to}

    # -- queue deletion (3.7.0) -------------------------------------------
    if queue is not None:
        @app.post("/api/queue/{task_id}/delete", dependencies=[Depends(auth_dep)])
        def delete_task(task_id: int, force: bool = Query(False)):
            r = queue.delete(task_id, force=force)
            if r["status"] == "refused":
                raise HTTPException(status_code=409, detail=r["reason"])
            return r

        class DeleteManyIn(BaseModel):
            ids: list[int] = Field(min_length=1)
            force: bool = False

        @app.post("/api/queue/delete", dependencies=[Depends(auth_dep)])
        def delete_tasks(r: DeleteManyIn):
            results = queue.delete_many(r.ids, force=r.force)
            refused = [x for x in results if x["status"] == "refused"]
            return {"ok": True, "results": results,
                    "refused": refused}

    # -- multi-account (3.7.0) -------------------------------------------
    if account_store is not None:
        @app.get("/api/accounts", dependencies=[Depends(auth_dep)])
        def list_accounts():
            return {"accounts": account_store.list()}

        class AccountAddIn(BaseModel):
            username: str | None = Field(default=None, max_length=64)
            user_id: int | None = None

        @app.post("/api/accounts", dependencies=[Depends(auth_dep)])
        def add_account(r: AccountAddIn):
            aid = account_store.add(username=r.username, user_id=r.user_id)
            return {"ok": True, "id": aid}

        @app.post("/api/accounts/{account_id}/disable", dependencies=[Depends(auth_dep)])
        async def disable_account(account_id: int):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            if account_manager is not None:
                # Runtime pause: stops this account's live pipeline AND the DB.
                return await account_manager.pause(account_id)
            account_store.disable(account_id)
            return {"ok": True}

        @app.post("/api/accounts/{account_id}/enable", dependencies=[Depends(auth_dep)])
        async def enable_account(account_id: int):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            if account_manager is not None:
                return await account_manager.resume(account_id)
            account_store.enable(account_id)
            return {"ok": True}

        @app.post("/api/accounts/{account_id}/remove", dependencies=[Depends(auth_dep)])
        async def remove_account(account_id: int, reassign_to: int | None = Query(None)):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            # Refuse the PRIMARY account BEFORE any disconnect: the removal
            # would fail with 409 anyway, and disconnecting it first would
            # leave the main live session torn down for nothing (QA
            # verifier finding H.2).
            if account_id == 1:
                raise HTTPException(status_code=409,
                                    detail="основной аккаунт нельзя удалить")
            # 3.15.1 (QA owner audit #6): a reassignment target must exist and
            # must not be the account being removed — otherwise sources/tasks
            # would dangle on a deleted row.
            if reassign_to is not None:
                if reassign_to == account_id:
                    raise HTTPException(status_code=400,
                                        detail="нельзя переназначить на удаляемый аккаунт")
                if account_store.get(reassign_to) is None:
                    raise HTTPException(status_code=400,
                                        detail="целевой аккаунт не найден")
            # 3.15.1 (QA owner audit #4): remove a CONNECTED account and the
            # live Telethon session used to stay running (no disconnect) — the
            # account row vanished while its client kept sending. Disconnect
            # FIRST, then remove.
            if account_manager is not None:
                await account_manager.disconnect(account_id)
            r = account_store.remove(account_id, reassign_sources_to=reassign_to)
            if not r["ok"]:
                raise HTTPException(status_code=409, detail=r.get("error", "cannot remove"))
            return r

    # -- live multi-account runtime (3.7.1) ---------------------------
    # Real per-account Telethon clients: connect / QR-login / status / pause /
    # resume / disconnect. These are the operations that were DB-only in 3.7.0.
    # All behind the same auth as the rest of the app (WebApp identity + the
    # password access-gate when enabled), so account management is centralized.
    if account_manager is not None:
        @app.get("/api/accounts/live", dependencies=[Depends(auth_dep)])
        def accounts_live():
            return {"accounts": account_manager.status_all()}

        @app.post("/api/accounts/{account_id}/connect", dependencies=[Depends(auth_dep)])
        async def account_connect(account_id: int):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            return await account_manager.connect(account_id)

        @app.post("/api/accounts/{account_id}/login", dependencies=[Depends(auth_dep)])
        async def account_login_start(account_id: int):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            return await account_manager.login_start(account_id)

        @app.get("/api/accounts/{account_id}/login", dependencies=[Depends(auth_dep)])
        async def account_login_poll(account_id: int):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            return await account_manager.login_poll(account_id)

        @app.post("/api/accounts/{account_id}/disconnect", dependencies=[Depends(auth_dep)])
        async def account_disconnect(account_id: int):
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            return await account_manager.disconnect(account_id)

        @app.post("/api/accounts/{account_id}/refresh", dependencies=[Depends(auth_dep)])
        async def account_refresh_sources(account_id: int):
            """3.13.0 T5.1 (FR-11): per-account source import.

            Enumerates THIS account's dialogs (its own client, not the
            primary's) and merges them into the unified catalog: a channel
            already in the catalog keeps its row (dedup by channel_id), a new
            one is created owned by this account, and every (channel, account)
            pair is recorded in source_accounts (the media resolver's
            candidate order). Paused/disconnected accounts -> 502 with the
            honest reason.
            """
            if account_manager is None or db_lock is None:
                raise HTTPException(status_code=503, detail="accounts unavailable")
            if account_store.get(account_id) is None:
                raise HTTPException(status_code=404, detail="account not found")
            try:
                client = account_manager.client_for(account_id)
            except RuntimeError as e:
                raise HTTPException(status_code=502, detail=str(e))
            from app.core import sources as sources_mod
            try:
                items = await sources_mod.enumerate_sources(client)
            except Exception as e:
                # No secrets in the reason: class name only.
                raise HTTPException(
                    status_code=502,
                    detail=f"source enumeration failed: {e.__class__.__name__}")
            with db_lock:
                res = database.import_sources([s.id for s in items],
                                              account_id=account_id)
            database.audit("sources.import", target=str(account_id),
                           detail=f"added={res['added']} existing={res['existing']}")
            return {"ok": True, "account_id": account_id, "total": len(items),
                    "added": res["added"], "existing": res["existing"]}


def _source_meta(database, source_id: int, source_cache=None) -> dict:
    """Best-effort (title, username) for a source id from the in-memory cache,
    falling back to the sources table (which only has channel_id + category)."""
    if source_cache is not None:
        for src in source_cache.get():
            if src.id == source_id:
                d = src.to_dict()
                return {"channel_id": source_id,
                        "username": d.get("username"), "title": d.get("title")}
    # 3.13.0 T9.4: when the live cache is empty (process restart before the
    # first refresh, Telegram offline) the sources table is all we have. Its
    # channel_id is the chat id (private channels have no username), so a
    # numeric id gets the honest t.me/c/ fallback inside message_link —
    # no username is invented.
    return {"channel_id": source_id, "username": None, "title": None}


async def _get_single_message(client, entity, msg_id):
    """Fetch one message by id, across Telethon versions (3.10.1 closeout).

    Telethon 1.45.0 REMOVED the singular ``client.get_message`` helper (the
    upstream API now exposes only ``get_messages``). Before we noticed, the
    media-forward paths below raised ``AttributeError`` in production, which
    the delivery classifier honestly reported as ``delivery_unknown``. This
    shim works on both old (<1.45, ``get_message``) and new (>=1.45,
    ``get_messages``) clients, and on test fakes that expose either.
    """
    if hasattr(client, "get_message"):
        return await client.get_message(entity, msg_id)
    msgs = await client.get_messages(entity, ids=[msg_id])
    return msgs[0] if msgs else None


async def _forward_original(client, dest_peer, src_peer, msg_id, reply_to):
    """Faithful forward (keeps the "forwarded from" header) across Telethon.

    Telethon 1.44+ REMOVED ``reply_to`` from ``client.forward_messages`` (and
    1.45 removed the singular ``get_message``), which silently broke the
    "переслать оригинал" button and, worse, broke forwarding into a forum
    TOPIC (the only way to target a topic is reply_to). The TL layer still
    supports ``reply_to`` on ForwardMessagesRequest, so on those versions we
    issue the raw request directly; on older Telethon the high-level API is
    used. Returns the list of forwarded messages.
    """
    import inspect as _inspect
    sig_params = _inspect.signature(client.forward_messages).parameters
    if "reply_to" in sig_params:
        msg = await _get_single_message(client, src_peer, msg_id)
        if msg is None:
            raise HTTPException(status_code=404,
                                detail="original message no longer exists")
        return await client.forward_messages(dest_peer, [msg],
                                             from_peer=src_peer,
                                             reply_to=reply_to)
    # Raw TL path (Telethon >= 1.44): single-id ForwardMessagesRequest with
    # an explicit reply_to (a forum topic id when targeting a topic).
    # Note: 1.45 no longer ships InputMessageEmpty; an absent reply_to is
    # simply left as None.
    from telethon.tl.functions.messages import ForwardMessagesRequest
    from telethon.tl.types import InputMessageID
    to_in = await client.get_input_entity(dest_peer)
    from_in = await client.get_input_entity(src_peer)
    rt = InputMessageID(id=int(reply_to)) if reply_to else None
    res = await client(ForwardMessagesRequest(to_peer=to_in, id=[int(msg_id)],
                                              from_peer=from_in, reply_to=rt))
    return list(getattr(res, "messages", None) or [])


def _delivery_error_kind(exc: BaseException) -> str:
    """Classify a send failure for safe retry semantics.

    * ``'definite'`` — Telegram answered that the send was rejected *before*
      delivering (FloodWait, forbidden, invalid peer, ...): the message was NOT
      sent, so a retry is safe.
    * ``'unknown'`` — a timeout / connection / transport error: the request may
      have reached Telegram and been delivered even though the client saw no
      confirmation. A retry could duplicate, so the UI must NOT auto-retry and
      should ask the user to verify in the channel first.
    """
    name = type(exc).__name__
    definite = {"FloodWaitError", "ChatWriteForbiddenError", "ChannelPrivateError",
                "PeerIdInvalidError", "UsernameInvalidError", "UsernameOccupiedError",
                "ChatForwardsRestrictedError",
                "MessageIdInvalidError", "ChatAdminRequiredError"}
    if name in definite:
        return "definite"
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "unknown"
    try:
        import telethon.errors as _te
        if isinstance(exc, _te.RPCError):
            return "definite" if name in definite else "unknown"
    except Exception:
        pass
    return "unknown"


async def _forward_custom(post, dest_channel, database, source_cache, client, queue,
                    reply_to: int | None = None, src_client=None,
                    frame_dir=None):
    """Send a captured post to a destination (chat or forum topic) WITH the
    user's (post) description.

    Telegram's `forward_messages` cannot change the caption, so a custom
    description requires re-sending the media. The caption is computed with the
    SAME renderer as the in-app preview (`post_render.render_post_caption` +
    `_caption_vars`), so what the user previewed is exactly what is sent.

    3.13.0 T5.2: `src_client` is the account that can SEE the source message
    (account-aware resolution; for primary-only posts it is `client` itself).
    When src_client IS the destination client (the 3.12.0 primary path) the
    media is sent DIRECTLY from the resolved Message (byte-for-byte unchanged);
    when the source was seen by a SECONDARY account the media is downloaded
    locally by THAT account and re-uploaded by `client` — a file_reference is
    never carried between sessions (FR-11).
    """
    from app.core import post_render
    from app.core.posts import KIND_ALBUM, KIND_LINK, KIND_TEXT

    try:
        dest_peer = await client.get_entity(dest_channel)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"destination not reachable: {e}") from None

    src = _source_meta(database, post.source_id, source_cache)
    rendered = post_render.render_post_caption(post, vars_=_caption_vars(post, src))
    caption = rendered.text
    src_client = src_client or client
    via_secondary = src_client is not client

    # 3.14.1 entities passthrough: only meaningful when the caption was NOT
    # user-edited and carries no template — then the rendered text can still
    # be byte-identical to the source and the original entities (bold, code,
    # links, ...) are passed through unchanged. Edited/templated captions are
    # sent as literal plain text (parse_mode=None below).
    _passthrough_possible = (not getattr(post, "caption_explicit", 0)
                             and not (post.caption_template or "").strip())

    async def _src_message():
        """Best-effort source-message resolution for entity passthrough.
        Never raises: a failure just degrades to plain text (honest)."""
        if not _passthrough_possible:
            return None
        try:
            return await _get_single_message(src_client, post.origin_chat,
                                             post.origin_msg_id)
        except Exception:
            return None

    def _ents(src_msg, src_text_attr):
        if src_msg is None:
            return None
        orig = getattr(src_msg, src_text_attr, None)
        return post_render.entities_for_send(
            orig, getattr(src_msg, "entities", None), caption)

    def _caption_send(caption_text, ents):
        """3.15.6 (owner, 3rd re-file): «ссылки на приватные каналы/группи
        всё не кликабельны». Root cause found in the FORWARD path: whenever
        the entity passthrough was impossible (edited/explicit/templated
        caption, or the source message could not be resolved) the caption
        went out as PLAIN text (parse_mode=None, formatting_entities=None)
        — so invite links and t.me links arrived WITHOUT hyperlink entities
        and were not clickable in Telegram. Fallback: the same safe HTML
        conversion every other send path uses («превью == отправка»);
        to_html escapes first, so injected markup stays impossible."""
        from app.core.rich_text import to_telegram_html
        if ents:
            return caption_text, {"parse_mode": None,
                                  "formatting_entities": ents}
        if caption_text:
            return to_telegram_html(caption_text), {"parse_mode": "HTML",
                                                    "formatting_entities": None}
        return caption_text, {"parse_mode": None,
                              "formatting_entities": None}

    async def _local_media(file_id: str, pos: int):
        """Secondary-account media: download locally through its own session;
        the path is re-uploaded by `client` (never a file_ref transfer)."""
        from app.core import media_cache
        it = next((x for x in post.items if int(x["pos"]) == pos), None)
        return await media_cache.get_or_download(
            src_client, file_id, Path(frame_dir).parent / "media-cache",
            key=f"fwd-{post.id}-{pos}",
            media_type=(it or {}).get("media_type") or "photo",
            origin_chat=post.origin_chat,
            origin_msg_id=(it or {}).get("origin_msg_id") or post.origin_msg_id)

    delivered = None
    try:
        if post.kind == KIND_ALBUM:
            ids = [it["origin_msg_id"] for it in post.items]
            if not ids:
                raise HTTPException(status_code=400, detail="album has no media items")
            if via_secondary:
                local = []
                missing = []
                for it in post.items:
                    if not it.get("file_id"):
                        missing.append(it["pos"])
                        continue
                    pth = await _local_media(it["file_id"], int(it["pos"]))
                    if pth is not None:
                        local.append(str(pth))
                    else:
                        missing.append(it["pos"])
                # FR-03 (product-completion): a PARTIAL album is never sent
                # silently — the operator must know exactly which items are
                # missing instead of receiving an incomplete media group.
                if len(post.items) > 10:
                    raise HTTPException(
                        status_code=409,
                        detail=(f"album has {len(post.items)} items; Telegram "
                                f"allows at most 10 per media group"))
                if missing:
                    raise HTTPException(
                        status_code=409,
                        detail=("album items no longer available via this "
                                "account (positions " +
                                ", ".join(str(m) for m in missing) +
                                "); re-capture the album or forward via the "
                                "primary account"))
                if not local:
                    raise HTTPException(status_code=404, detail="album media no longer available")
                sm = await _src_message()
                _cap, _ck = _caption_send(caption, _ents(sm, "caption"))
                delivered = await client.send_file(dest_peer, local, caption=_cap,
                                                   **_ck,
                                                   reply_to=reply_to)
            else:
                msgs = await client.get_messages(post.origin_chat, ids=ids)
                media = [m.media for m in (msgs or []) if m is not None and m.media is not None]
                # FR-03: never truncate an album silently — Telegram's server
                # cap is 10, so >10 means the capture itself was wrong; say so
                # instead of delivering an incomplete group.
                if len(post.items) > 10:
                    raise HTTPException(
                        status_code=409,
                        detail=(f"album has {len(post.items)} items; Telegram "
                                f"allows at most 10 per media group"))
                if len(media) < len(ids):
                    gone = len(ids) - len(media)
                    raise HTTPException(
                        status_code=409,
                        detail=(f"{gone} of {len(ids)} album items are no "
                                f"longer available in the source"))
                if not media:
                    raise HTTPException(status_code=404, detail="album media no longer available")
                # the album caption lives on the first item that carries one
                cap_src = next((m for m in (msgs or [])
                                if m is not None and getattr(m, "caption", None)), None)
                ents = None
                if cap_src is not None:
                    ents = post_render.entities_for_send(
                        cap_src.caption, getattr(cap_src, "entities", None), caption)
                _cap, _ck = _caption_send(caption, ents)
                delivered = await client.send_file(dest_peer, media, caption=_cap,
                                                   **_ck,
                                                   reply_to=reply_to)
        elif post.kind in (KIND_TEXT, KIND_LINK):
            sm = await _src_message()
            _cap, _ck = _caption_send(caption or (post.caption or ""),
                                      _ents(sm, "message"))
            delivered = await client.send_message(dest_peer, _cap, reply_to=reply_to,
                                                  **_ck)
        else:
            if via_secondary:
                it0 = next((it for it in post.items if it["pos"] == 1), None)
                if it0 is None or not it0.get("file_id"):
                    raise HTTPException(status_code=404, detail="original media no longer exists")
                pth = await _local_media(it0["file_id"], 1)
                if pth is None:
                    raise HTTPException(status_code=404, detail="original media no longer exists")
                sm = await _src_message()
                _cap, _ck = _caption_send(caption, _ents(sm, "caption"))
                delivered = await client.send_file(dest_peer, str(pth), caption=_cap,
                                                   **_ck,
                                                   reply_to=reply_to)
            else:
                msg = await _get_single_message(client, post.origin_chat, post.origin_msg_id)
                if msg is None or msg.media is None:
                    raise HTTPException(status_code=404, detail="original media no longer exists")
                _cap, _ck = _caption_send(caption, _ents(msg, "caption"))
                delivered = await client.send_file(dest_peer, msg.media, caption=_cap,
                                                   **_ck,
                                                   reply_to=reply_to)
    except HTTPException:
        raise
    except Exception as e:
        if _delivery_error_kind(e) == "unknown":
            # 3.10.1 closeout: make the unknown outcome diagnosable — log the
            # underlying exception type (no secrets, no media content).
            log.warning(
                "forward custom delivery_unknown post=%s dest=%s reply_to=%s: %s: %s",
                post.id, dest_peer, reply_to, type(e).__name__, e)
            # 3.13.0 T8.4: honest audit row for the UNKNOWN outcome.
            try:
                database.audit(
                    "post.forward.unknown",
                    target=f"post {post.id} -> {dest_channel}"
                           + (f":{reply_to}" if reply_to else ""),
                    detail=f"mode=custom, error={type(e).__name__}")
            except Exception:
                pass
            return {"ok": False, "status": "delivery_unknown", "mode": "custom",
                    "detail": ("Состояние отправки неизвестно: сообщение могло уже "
                               "быть доставлено. Автоповтор не выполняется, чтобы не "
                               "создавать дубликат — проверьте канал и при необходимости "
                               "отправьте повторно вручную.")}
        raise HTTPException(status_code=502, detail=f"send failed: {e}") from None

    # 3.10.1: audit-only recording (see forward_post: the old phantom queue
    # task dead-lettered on re-fetch and polluted the queue history).
    try:
        database.audit("post.forward", target=f"post {post.id} -> {dest_channel}"
                       + (f":{reply_to}" if reply_to else ""),
                       detail="mode=custom")
    except Exception:
        pass
    # 3.13.0 FR-09.3: ledger (see forward_post) — custom-mode successes are
    # recorded too, so the duplicate guard covers both modes.
    try:
        database.record_forwarded(
            dest_channel, reply_to, post.source_id, post.origin_msg_id,
            "custom", delivered_msg_id=getattr(delivered, "id", None))
    except Exception:
        pass
    return {"ok": True, "mode": "custom",
            "delivered_msg_id": getattr(delivered, "id", None),
            "caption_truncated": False, "topic_id": reply_to}


def _description_prefix(post, database) -> str:
    """3.17.0: the locally generated ASR description (settings `desc:<id>`),
    prepended as the FIRST caption block before the owner's own links/grid.
    Empty when nothing was generated — never invents text."""
    if database is None:
        return ""
    try:
        return (database.get_setting("desc:" + str(post.id)) or "").strip()
    except Exception:
        return ""


def _post_rendered_caption(post, src: dict, database=None, rule_resolver=None):
    """3.17.0 wrapper: the generated description goes FIRST, then whatever the
    owner's rules/template produce. Preview == send for both."""
    rc = _post_rendered_caption_base(post, src, database, rule_resolver)
    desc = _description_prefix(post, database)
    if desc and rc is not None:
        from app.core import post_render
        rc.text = desc + "\n\n" + (rc.text or "")
        rc.truncated = len(rc.text) > post_render.TG_TEXT_LIMIT
        rc.original_length += len(desc) + 2
    return rc


def _post_rendered_caption_base(post, src: dict, database=None,
                                rule_resolver=None):
    """3.13.0 T1.1 (FR-06): the caption preview for a post — preview == send.

    * caption_explicit=1 (operator edited the description): rendered with the
      post's own mode/template — exactly what the custom-forward and send
      paths deliver.
    * caption_explicit=0: rendered with the RULES via the same function the
      auto-send path uses (rules.apply_caption) — so the preview shows what
      auto-send will deliver, not a different renderer's guess.
    """
    from app.core import post_render
    if getattr(post, "caption_explicit", 0):
        return post_render.render_post_caption(post, vars_=_caption_vars(post, src))
    if rule_resolver is None or database is None:
        # No rule context (test/stub app): fall back to the post's own config
        # (historical behaviour).
        return post_render.render_post_caption(post, vars_=_caption_vars(post, src))
    eff = rule_resolver.effective(post.source_id, database.assignment_for(post.source_id))
    base = post.caption or ""
    return post_render.RenderedCaption(
        text=rulesmod.apply_caption(eff, base, _caption_vars(post, src)),
        truncated=False, original_length=len(base),
        limit=post_render.TG_TEXT_LIMIT)


def _delivered_caption_text(post, database=None, source_cache=None,
                            rule_resolver=None) -> str:
    """3.15.7: the EXACT caption text the send path delivers for this post.

    One renderer for every consumer: the in-app preview
    (`_post_rendered_caption` — rules for auto posts, post_render for the
    operator's edited caption), the caption propagation to an already
    published message (PUT /caption) and the re-publish after «Новый кадр».
    The old code read `post.caption` raw there, so a mode/template edit
    (e.g. prepend mode) silently lost its template on the published copy.
    Falls back to the raw caption when the rule context is unavailable (a
    stub/test app) — never raises, never invents text.
    """
    try:
        src = (_source_meta(database, post.source_id, source_cache)
               if database is not None else {})
        return _post_rendered_caption(post, src, database, rule_resolver).text or ""
    except Exception:
        return getattr(post, "caption", "") or ""


def _caption_vars(post, src: dict) -> dict:
    import time as _time

    from app.core import rules as _rules
    t = _time.localtime(post.ts)
    # 3.13.0 fix: the {original_caption} variable must be the ORIGINAL text.
    # For rule posts post.caption IS the original (edits are explicit-mode),
    # but an explicit post's caption is the operator's TEMPLATE — feeding it
    # back as original_caption rendered the placeholders recursively in the
    # preview ("Пост {date}: {original_caption}" literally). caption_original
    # is the capture-time text (backfilled for legacy rows) and is exactly
    # what the send path uses (msg.text at capture time).
    original = post.caption_original or post.caption or ""
    return _rules.caption_vars(
        source_title=src.get("title") or "",
        source_username=src.get("username") or "",
        date=_time.strftime("%d.%m.%Y", t), time=_time.strftime("%H:%M", t),
        original_caption=original,
        category="", source_link="")


def _post_topic_media_type(post) -> str:
    """The content type the Topic engine sees for this post (3.10.1).

    Mirrors the send path (processor._process_topics): an album item is
    routed as type "album" (not the first item's type), and media-less posts
    (text/link) are "other".
    """
    if post.kind == "album":
        return "album"
    mt = post.media_type or ""
    return "other" if mt in ("", "none") else mt


def _post_preview_dt(post) -> tuple[str, str]:
    import time as _time
    t = _time.localtime(post.ts)
    return _time.strftime("%d.%m.%Y", t), _time.strftime("%H:%M", t)
