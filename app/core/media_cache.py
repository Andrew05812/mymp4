"""On-demand media cache (3.7.1, fixed 2026-12-11).

Downloads a Telegram asset and caches it to disk so the Mini App can show the
REAL thumbnail / playable file instead of a decorative icon.

Resolution strategy (the 2026-12-11 production fix): Telethon's
``download_media`` downloads real bytes only when given a Message/Media
object. A bare numeric ``file_id`` string is interpreted as a *bot* file id
(``utils.resolve_bot_file_id``), resolves to ``None`` for channel messages and
the call then silently returns WITHOUT writing anything and WITHOUT raising.
The old implementation treated that as "downloaded, just empty" and returned
``None`` with no log -- every media request 404'd in ~2ms and the UI showed
"недоступно" for all 359 posts. So the cache now resolves the source message
first (``get_messages(origin_chat, ids=[origin_msg_id])``) and downloads THAT.
The bare ``file_id`` is kept as a last-resort fallback for callers that only
have the id (and for genuine Bot-API file ids, which DO resolve).

Honest failure semantics: every failure path is logged and mapped to a typed
exception -- ``SourceGone`` (message deleted in Telegram -> API 410) or
``DownloadFailed`` (message exists but bytes could not be fetched -> API 502);
``None`` is reserved for degenerate requests (no file_id, no download support,
unwritable cache dir -> API 404). A failed or empty download is never cached,
so a later retry can succeed.

Atomicity: bytes land in ``<name>.part`` and are renamed into place only when
complete and non-empty, so a truncated cache file can never be served.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

# Per-key download locks: two concurrent requests for the same (post,pos) must
# not both download and write the same cache file (partial-write race). Keys are
# bounded by the number of posts, so the dict stays finite.
_locks: dict[str, asyncio.Lock] = {}


def _lock_for(key: str) -> asyncio.Lock:
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    return lock

# Extension per media type for the on-disk cache (best-effort; the API sniffs
# the real content type from magic bytes, so the extension only aids
# identification).
_EXT = {
    "photo": ".jpg",
    "video": ".mp4",
    "video_note": ".mp4",
    "animation": ".gif",
    "document": ".bin",
}


def _safe_name(key: str) -> str:
    """A short stable filename for a cache key (e.g. '42-3')."""
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:24]


class MediaError(Exception):
    """Base for typed media failures (the API maps these to HTTP codes)."""


class SourceGone(MediaError):
    """The source Telegram message no longer exists (deleted / no access).
    Permanent for this item -- the API maps this to 410 Gone."""


class DownloadFailed(MediaError):
    """The message exists but its bytes could not be fetched right now
    (network, proxy, Telegram hiccup, silent no-op). Retryable -> API 502."""


def _cleanup(part: Path) -> None:
    try:
        part.unlink(missing_ok=True)
    except OSError:
        pass


async def _resolve_message(client, origin_chat: int, origin_msg_id: int):
    """Fetch the source Message for (origin_chat, origin_msg_id).

    Raises ``SourceGone`` when the message is definitively absent and
    ``DownloadFailed`` when it cannot be resolved right now."""
    get = getattr(client, "get_messages", None)
    if get is None:
        raise DownloadFailed("client cannot resolve messages (no get_messages)")
    try:
        msgs = await get(origin_chat, ids=[origin_msg_id])
    except Exception as e:
        raise DownloadFailed(
            f"message resolve failed: {type(e).__name__}: {e}") from e
    # Telethon returns a list for ids=<list>; tolerate a single Message too.
    msg = (msgs[0] if msgs else None) if isinstance(msgs, (list, tuple)) else msgs
    if msg is None:
        raise SourceGone(
            f"source message {origin_msg_id} in chat {origin_chat} not found")
    return msg


async def get_or_download(client, file_id: str, cache_dir, *, key: str,
                          media_type: str,
                          origin_chat: int | None = None,
                          origin_msg_id: int | None = None):
    """Return a cached (or freshly downloaded) local path.

    Failures raise ``SourceGone`` (API 410) / ``DownloadFailed`` (API 502);
    ``None`` means the request is degenerate (no file_id, no download support,
    unwritable cache dir) and the API answers 404. The cache is content-
    addressed by ``(post, pos)`` (``key``), so re-requesting the same item is a
    no-op once present. A 0-byte / failed download is not cached (so a later
    retry can succeed). When ``origin_chat``+``origin_msg_id`` are given the
    source Message is resolved and downloaded -- the only reliable Telethon
    input; the bare ``file_id`` alone silently no-ops for channel messages.
    """
    dl = getattr(client, "download_media", None)
    if dl is None or not file_id:
        return None
    cache_dir = Path(cache_dir)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning("media cache dir unavailable key=%s: %s", key, e)
        return None
    ext = _EXT.get(media_type, ".bin")
    path = cache_dir / f"{_safe_name(key)}{ext}"
    # Fast path: already cached (no lock needed).
    if path.is_file() and path.stat().st_size > 0:
        return path
    async with _lock_for(key):
        # Re-check under the lock: another coroutine may have just filled it.
        if path.is_file() and path.stat().st_size > 0:
            return path
        # Resolve the download target: the source MESSAGE when we know it
        # (the only reliable Telethon input), else the bare file_id (legacy
        # fallback / genuine Bot-API file ids).
        if origin_chat is not None and origin_msg_id is not None:
            target = await _resolve_message(client, origin_chat, origin_msg_id)
        else:
            target = file_id
        part = path.with_name(path.name + ".part")
        try:
            await dl(target, file=str(part))
        except asyncio.CancelledError:
            _cleanup(part)
            raise
        except Exception as e:  # a bad download must not 500 the API
            _cleanup(part)
            log.warning("media download failed key=%s: %s", key, e)
            raise DownloadFailed(f"{type(e).__name__}: {e}") from e
        try:
            if not part.is_file() or part.stat().st_size == 0:
                _cleanup(part)
                # This is the exact shape of the 2026-12-11 production bug:
                # Telethon returned without writing anything (bare file_id ->
                # resolve_bot_file_id -> None). Log it -- never again silently.
                log.warning(
                    "media download produced no file key=%s (media_type=%s) -- "
                    "client returned without writing; bare file_id downloads "
                    "silently no-op in Telethon", key, media_type)
                raise DownloadFailed("download produced no file")
            os.replace(part, path)
        except OSError as e:
            _cleanup(part)
            log.warning("media cache write failed key=%s: %s", key, e)
            raise DownloadFailed(f"cache write failed: {e}") from e
        return path