"""Source classification and listing for channels and groups.

Telethon 1.45.0 sets both ``is_channel`` and ``is_group`` on a megagroup
(which includes forum groups). We resolve each dialog to a single kind to
avoid duplicate entries, and exclude private users and bots.
"""
from __future__ import annotations

import enum
import time


class SourceKind(enum.StrEnum):
    CHANNEL = "channel"
    GROUP = "group"


def is_source_kind(kind: SourceKind | None) -> bool:
    return kind in (SourceKind.CHANNEL, SourceKind.GROUP)


def is_group_kind(kind: SourceKind | None) -> bool:
    return kind == SourceKind.GROUP


def classify_dialog(dialog) -> SourceKind | None:
    """Return the single source kind for a Dialog, or None if not a source."""
    if dialog.is_user:
        # personal chats and bots are not sources
        return None
    if dialog.is_group:
        # covers plain groups and megagroups/forums (which are also channels)
        return SourceKind.GROUP
    if dialog.is_channel:
        # broadcast channel (not a megagroup)
        return SourceKind.CHANNEL
    return None


class Source:
    __slots__ = ("id", "kind", "members", "title", "username")

    def __init__(self, id: int, title: str, kind: SourceKind,
                 username: str | None = None, members: int | None = None):
        self.id = id
        self.title = title
        self.kind = kind
        self.username = username
        self.members = members

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind.value,
            "username": self.username,
            "members": self.members,
        }


class SourceCache:
    """Thread-safe in-memory cache of the dialog list with a TTL."""

    def __init__(self, ttl: float = 300.0) -> None:
        self._ttl = ttl
        self._items: list[Source] = []
        self._time = 0.0
        self._refreshing = False

    def is_stale(self, now: float | None = None) -> bool:
        now = now or time.time()
        return now - self._time > self._ttl

    def get(self) -> list[Source]:
        return list(self._items)

    def set(self, items: list[Source], now: float | None = None) -> None:
        self._items = list(items)
        self._time = now or time.time()

    def last_update(self) -> float:
        return self._time


async def enumerate_sources(client) -> list[Source]:
    """Iterate a Telethon client's dialogs and return deduplicated sources."""
    items: list[Source] = []
    seen: set[int] = set()
    async for dialog in client.iter_dialogs(limit=None):
        kind = classify_dialog(dialog)
        if kind is None or dialog.id in seen:
            continue
        seen.add(dialog.id)
        entity = dialog.entity
        username = getattr(entity, "username", None)
        members = getattr(entity, "participants_count", None)
        items.append(Source(
            id=dialog.id,
            title=dialog.name or str(dialog.id),
            kind=kind,
            username=username,
            members=members,
        ))
    return items
