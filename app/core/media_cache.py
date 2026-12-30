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
import time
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
    if dl is None:
        return None
    # 3.15.4: a bare file_id alone is NOT enough to bail out — when the origin
    # message can be resolved (origin_chat + origin_msg_id) the download works
    # without any file_id (the only reliable Telethon input). The old gate
    # rejected such calls and frames were silently skipped.
    if not file_id and (origin_chat is None or origin_msg_id is None):
        return None
    cache_dir = Path(cache_dir)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning("media cache dir unavailable key=%s: %s", key, e)
        return None
    ext = _EXT.get(media_type, ".bin")
    path = cache_dir / f"{_safe_name(key)}{ext}"
    # Fast path: already cached (no lock needed). Touch mtime so LRU eviction
    # reflects real usage (3.11.0).
    if path.is_file() and path.stat().st_size > 0:
        touch(path)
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
            # 3.15.4 diagnostics: a resolved message WITHOUT media makes
            # download_media a silent no-op (the exact «produced no file»
            # shape in prod). Fail loudly instead, and fall back to the bare
            # file_id when we have one.
            if getattr(target, "media", None) is None and not file_id:
                raise DownloadFailed(
                    f"source message {origin_msg_id} in {origin_chat} has no "
                    "media to download")
            if getattr(target, "media", None) is None:
                target = file_id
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
        # 3.11.0: keep the cache bounded -- evict least-recently-used files
        # when the directory grows past the cap (best-effort, never fatal).
        enforce_size_limit(cache_dir)
        return path


# -- 3.11.0 bounded cache ------------------------------------------------------
# Production evidence (2026-12-12): data/media-cache held 1.2 GB including a
# single 617 MB video, with no eviction anywhere. The cache is a *cache*:
# every file is re-downloadable from Telegram, so evicting the least recently
# used entries is always safe. .part files (an in-flight download) and files
# touched within the last few minutes are never evicted.

DEFAULT_MAX_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
# 3.24.1: separate, smaller budget for the prefix cache sub-directory
PREFIX_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB

_MIN_AGE_SECONDS = 600  # protect files written/served in the last 10 minutes


async def try_preview_thumb(client, message, dest_path) -> bool:
    """3.16.1 (owner: «сделай кадр без загрузки видео вообще, даже в первый
    раз»): the FIRST frame without downloading the video.

    Telegram's servers attach small preview thumbnails to video messages
    (``Document.thumbs``) — a few-KB JPEG of the video's opening moment,
    and ``PhotoCachedSize``/``PhotoStrippedSize`` variants are often EMBEDDED
    in the message object itself (zero extra requests). This is not a
    byte-range fetch (MTProto has none) — it is the platform's own server
    preview, which is exactly a single frame.

    Best effort by contract: any missing attribute, empty thumb list or
    transfer failure returns False and the caller falls back to the normal
    whole-file download path. Never raises."""
    try:
        from telethon import types as _t
        doc = getattr(message, "video", None)
        if doc is None:
            doc = getattr(message, "document", None)
        thumbs = list(getattr(doc, "thumbs", None) or [])
        photos = [t for t in thumbs if isinstance(t, (
            _t.PhotoCachedSize, _t.PhotoStrippedSize,
            _t.PhotoSize, _t.PhotoSizeProgressive))]
        if not photos:
            return False

        def _rank(t):
            if isinstance(t, _t.PhotoSizeProgressive):
                return max(t.sizes or [0])
            if isinstance(t, _t.PhotoSize):
                return int(getattr(t, "size", 0) or 0)
            return len(getattr(t, "bytes", b"") or b"")

        best = max(photos, key=_rank)
        data = await client.download_media(message, file=bytes, thumb=best)
        if not data:
            return False
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        log.info("preview thumb: %s (%d bytes)", dest.name, len(data))
        return True
    except Exception as e:  # best effort — never break the frame flow
        log.warning("preview thumb failed: %s: %s", type(e).__name__, e)
        return False


async def fetch_prefix_cached(client, document, length: int, cache_dir, *,
                              key: str, chunk: int = 1024 * 1024,
                              workers: int = 6, offset: int = 0):
    """3.22.3 — ``fetch_prefix()`` with an on-disk cache.

    Owner ask: "чтобы не грузить каждый раз видео". A repeated fast
    description of the same post previously re-fetched the same leading
    bytes over MTProxy every time (~60-90 s at 130 KB/s). The first call
    stores the prefix under a stable ``key``; every later call is served
    from disk with ZERO network. A 0-byte / failed write is not cached (a
    retry may succeed), and the shared LRU (``enforce_size_limit``) keeps
    the directory under the media-cache cap. Returns ``(data, cached)``.
    """
    try:
        # 3.24.1 (prod probe: the shared media-cache held 8.2 GB of FULL
        # videos — over the 4 GiB budget — so the LRU evicted every freshly
        # written prefix .bin within minutes and the cache never hit):
        # prefixes live in their OWN sub-directory with their own budget,
        # invisible to the full-video LRU.
        cache_dir = Path(cache_dir) / "prefixes"
        cache_dir.mkdir(parents=True, exist_ok=True)
        path = cache_dir / f"prefix-{_safe_name(key)}.bin"
        if path.is_file():
            try:
                if path.stat().st_size > 0:
                    touch(path)
                    return path.read_bytes(), True
            except OSError as e:
                log.warning("prefix cache read failed key=%s: %s", key, e)
        data = await fetch_prefix(client, document, length,
                                  chunk=chunk, workers=workers, offset=offset)
        if data:
            part = cache_dir / f"prefix-{_safe_name(key)}.bin.part"
            try:
                part.write_bytes(data)
                part.replace(path)
                enforce_size_limit(cache_dir, PREFIX_MAX_BYTES)
            except OSError as e:
                log.warning("prefix cache write failed key=%s: %s", key, e)
                _cleanup(part)
        return data, False
    except Exception as e:
        log.warning("fetch_prefix_cached failed key=%s: %s", key, e)
        return b"", False


async def fetch_prefix(client, document, length: int, *,
                       chunk: int = 1024 * 1024, workers: int = 6,
                       offset: int = 0):
    """3.16.2: PARTIAL fetch of a file's beginning — the MTProto range
    request the official player uses for seeking
    (``upload.getFile(location, offset, limit)``). Returns the assembled
    prefix bytes, or ``None`` on ANY failure (caller falls back to the
    whole-file download). Parallel chunk waves keep the MTProxy pipe busy.

    Never raises. Offset/limit granularity: offsets must be divisible by
    1KB (chunk default 1MB satisfies that); a short chunk = EOF."""
    try:
        from telethon import errors as terr
        from telethon.tl.functions.upload import GetFileRequest
        from telethon.tl.types import InputDocumentFileLocation
        loc = InputDocumentFileLocation(
            id=document.id, access_hash=document.access_hash,
            file_reference=document.file_reference, thumb_size="")
        sender0 = getattr(client, "_sender", None)
        state = {"sender": sender0 if sender0 is not None else client}

        async def grab(off):
            req = GetFileRequest(loc, off, chunk)
            try:
                res = await client._call(state["sender"], req)
            except terr.FileMigrateError as e:
                state["sender"] = await client._borrow_exported_sender(e.new_dc)
                res = await client._call(state["sender"], req)
            return off, (res.bytes if hasattr(res, "bytes") else bytes(res))

        # 3.26.0: byte-range windows BEYOND the beginning (the audio of a
        # clip often starts minutes in — the caller probes 33%/66%). The
        # offset must sit on a 1KB boundary (MTProto granularity).
        base = max(0, int(offset)) & ~1023
        offs = list(range(base, base + max(chunk, int(length)), chunk))
        done: dict = {}
        i = 0
        eof = False
        while i < len(offs) and not eof:
            results = await asyncio.gather(
                *(grab(o) for o in offs[i:i + workers]),
                return_exceptions=True)
            for res in results:
                if isinstance(res, Exception):
                    raise res  # caller degrades to the full download
                off, b = res
                done[off] = b
                if len(b) < chunk:
                    eof = True
            i += workers
        out = b"".join(done[o] for o in sorted(done))
        if not out:
            return None
        log.info("fetch_prefix: %d bytes at offset %d (%d chunks)",
                 len(out), base, len(done))
        return out[:max(0, min(int(length), len(out)))]
    except Exception as e:
        log.warning("fetch_prefix failed: %s: %s", type(e).__name__, e)
        return None


def max_bytes() -> int:
    """Cap for a single cache directory (env ``MEDIA_CACHE_MAX_MB``)."""
    raw = os.environ.get("MEDIA_CACHE_MAX_MB", "")
    try:
        mb = int(raw)
        if mb > 0:
            return mb * 1024 * 1024
    except ValueError:
        pass
    return DEFAULT_MAX_BYTES


def touch(path) -> None:
    """Mark a served cache file as most-recently-used (mtime = now)."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def enforce_size_limit(cache_dir, limit: int | None = None) -> int:
    """Evict least-recently-modified files until the directory fits `limit`.

    Returns the number of bytes freed. Never touches ``.part`` files and never
    evicts a file modified within the last ``_MIN_AGE_SECONDS`` (a download may
    still be in flight or the file is being served right now). Safe to call
    after every write; failures are logged, never raised -- cache management
    must not break a media request.
    """
    try:
        cache_dir = Path(cache_dir)
        limit = max_bytes() if limit is None else limit
        if limit <= 0 or not cache_dir.is_dir():
            return 0
        now = time.time()
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for p in cache_dir.iterdir():
            if not p.is_file() or p.name.endswith(".part"):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            total += st.st_size
            entries.append((st.st_mtime, st.st_size, p))
        if total <= limit:
            return 0
        entries.sort()  # oldest mtime first == least recently used
        freed = 0
        for mtime, size, p in entries:
            if total <= limit:
                break
            if now - mtime < _MIN_AGE_SECONDS:
                continue  # too recent to evict safely
            try:
                p.unlink()
            except OSError as e:
                log.warning("cache evict failed %s: %s", p.name, e)
                continue
            total -= size
            freed += size
            log.info("cache evicted %s (%d bytes) to stay under cap",
                     p.name, size)
        if freed:
            log.info("cache eviction freed %d bytes", freed)
        return freed
    except Exception as e:  # never let cache management break a request
        log.warning("cache size enforcement failed: %s", e)
        return 0