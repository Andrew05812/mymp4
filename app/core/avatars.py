"""Telegram profile-photo cache for sources (kept on the mini PC only).

Avatars are downloaded on demand from the existing Telethon session, cached
locally as JPEG files named by the marked source id, and served through a
protected endpoint. Concurrency is bounded so photo downloads never disturb
the Telegram forwarding event loop.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path


class AvatarCache:
    def __init__(self, data_dir, max_concurrent: int = 3, max_age: int = 86400) -> None:
        self._dir = Path(data_dir) / "avatars"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._sem = asyncio.Semaphore(max_concurrent)
        self._max_age = max_age

    # -- paths ------------------------------------------------------------
    def path_for(self, channel_id: int) -> Path:
        return self._dir / f"{channel_id}.jpg"

    def _meta_for(self, channel_id: int) -> Path:
        return self._dir / f"{channel_id}.meta.json"

    def get(self, channel_id: int) -> Path | None:
        p = self.path_for(channel_id)
        if p.is_file() and p.stat().st_size > 0:
            return p
        return None

    def is_fresh(self, channel_id: int) -> bool:
        p = self.path_for(channel_id)
        if not (p.is_file() and p.stat().st_size > 0):
            return False
        return time.time() - p.stat().st_mtime < self._max_age

    def stored_photo_id(self, channel_id: int) -> str | None:
        m = self._meta_for(channel_id)
        try:
            return json.loads(m.read_text()).get("photo_id")
        except Exception:
            return None

    def _write(self, channel_id: int, photo: bytes, photo_id: str | None) -> Path:
        p = self.path_for(channel_id)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(photo)
        tmp.replace(p)
        import contextlib
        with contextlib.suppress(Exception):
            self._meta_for(channel_id).write_text(
                json.dumps({"photo_id": photo_id, "ts": int(time.time())})
            )
        return p

    async def fetch(self, client, channel_id: int, photo_id: str | None = None) -> Path | None:
        """Download the profile photo for a source id (bounded concurrency)."""
        async with self._sem:
            try:
                entity = await client.get_entity(channel_id)
                photo = await client.download_profile_photo(
                    entity, file=bytes, download_big=True
                )
            except Exception:
                return None
            if not photo:
                return None
            return self._write(channel_id, photo, photo_id)

    async def ensure(self, client, channel_id: int,
                     photo_id: str | None = None) -> Path | None:
        """Return a cached photo, fetching it only when missing or changed."""
        cached = self.get(channel_id)
        if cached is not None and (
                photo_id is None or photo_id == self.stored_photo_id(channel_id)
        ):
            return cached
        # missing or photo changed -> fetch (bounded by semaphore)
        return await self.fetch(client, channel_id, photo_id)
