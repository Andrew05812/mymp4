"""On-demand media cache (3.7.1).

Downloads a Telegram asset by its stable ``file_id`` and caches it to disk, so
the Mini App can show the REAL thumbnail / file instead of a decorative icon.

Honest transport boundary: when the client cannot actually download (the
isolated E2E transport, a not-authorized client, a lost file), :func:`
get_or_download` returns ``None`` and the API answers 404 — the UI then falls
back to the content-type icon. It never fakes a real asset.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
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

# Extension per media type for the on-disk cache (best-effort; the API serves
# with an explicit media_type, so the extension only aids identification).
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


async def get_or_download(client, file_id: str, cache_dir, *, key: str,
                          media_type: str):
    """Return a cached (or freshly downloaded) local path, or None.

    The cache is content-addressed by ``(post, pos)`` (``key``), so re-requesting
    the same item is a no-op once present. A 0-byte / failed download is not
    cached (so a later retry can succeed).
    """
    dl = getattr(client, "download_media", None)
    if dl is None or not file_id:
        return None
    cache_dir = Path(cache_dir)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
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
        try:
            await dl(file_id, file=str(path))
        except Exception as e:  # isolated: a bad download must not 500 the API
            log.warning("media download failed key=%s: %s", key, e)
            return None
        try:
            if not path.is_file() or path.stat().st_size == 0:
                return None
        except OSError:
            return None
        return path
