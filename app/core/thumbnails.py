"""Lazy JPEG thumbnails for list cards (3.11.0 performance fix).

Production evidence (2026-12-12): every post-list render made the frontend
download FULL-SIZE assets as Blobs -- hundreds of MB per page load (the cache
held a single 617 MB video), which froze the Mini App and starved search.
Cards must only ever fetch a small JPEG.

This module turns an already-cached full-size photo into a small JPEG
thumbnail. Videos are NOT handled here: single videos are represented by the
generated frame (app.core.frames) and videos without a frame intentionally
show an icon in lists (the full file must never be downloaded for a card).

Design:
  * Thumbnails are generated ON DEMAND, on first request, from the cached
    full file -- no background sweep, no eager work.
  * Output is content-addressed by cache key: ``<safe>.jpg``; once present it
    is served from disk until evicted.
  * Atomic write (.part + os.replace) -- the same contract as media_cache.
  * PIL failures (corrupt source, unsupported format) degrade to ``None``:
    the API answers 404 and the card keeps its type icon. Never 500.
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

THUMB_MAX_EDGE = 480      # long edge in px; card cells are ~110 px, 480 is
                          # generous for retina previews without being heavy
THUMB_QUALITY = 78
THUMB_DIR_MAX_BYTES = 256 * 1024 * 1024  # 256 MiB cap for the thumb dir


def thumb_path(cache_key: str, thumb_dir) -> Path:
    name = hashlib.sha1(str(cache_key).encode("utf-8")).hexdigest()[:24] + ".jpg"
    return Path(thumb_dir) / name


def make_thumb(src_path, cache_key: str, thumb_dir) -> Path | None:
    """Create (or reuse) the JPEG thumbnail for ``src_path``.

    Returns the thumbnail path, or ``None`` when no thumbnail could be
    produced (bad image, missing PIL, IO error). Synchronous by design --
    callers run it via ``asyncio.to_thread`` so PIL never blocks the loop.
    """
    part = None
    try:
        thumb_dir = Path(thumb_dir)
        thumb_dir.mkdir(parents=True, exist_ok=True)
        out = thumb_path(cache_key, thumb_dir)
        if out.is_file() and out.stat().st_size > 0:
            return out
        from PIL import Image  # lazy: pillow is an optional heavy import
        with Image.open(src_path) as im:
            im.thumbnail((THUMB_MAX_EDGE, THUMB_MAX_EDGE))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            part = out.with_name(out.name + ".part")
            im.save(part, "JPEG", quality=THUMB_QUALITY)
        os.replace(part, out)
        # Keep the thumb dir bounded (reuses the generic LRU evictor).
        from app.core import media_cache
        media_cache.enforce_size_limit(thumb_dir, THUMB_DIR_MAX_BYTES)
        return out
    except Exception as e:
        if part is not None:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        log.warning("thumb generation failed key=%s: %s", cache_key, e)
        return None