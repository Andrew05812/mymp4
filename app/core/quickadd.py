"""Quick-add a Telegram source from a username, t.me URL or numeric id.

Resolves the reference through the current Telethon session, classifies the
entity and returns its identity so the Mini App can assign it to a category.
We never auto-join groups or bypass Telegram privacy; we only resolve a peer
the session already has access to.
"""
from __future__ import annotations

import re

from app.core import sources
from app.core.events import Ev


def _parse_ref(ref: str) -> str:
    """Normalise a t.me/joinchat link or @username into a resolvable peer."""
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("empty reference")
    m = re.match(r"https?://t\.me/([\w+]+)", ref)
    if m:
        return m.group(1)
    if ref.startswith("@"):
        return ref[1:]
    if ref.startswith("t.me/"):
        return ref[5:]
    return ref


def _is_id(ref: str) -> int | None:
    try:
        return int(ref)
    except ValueError:
        return None


async def resolve_and_add(client, database, *, ref: str, db_lock=None) -> dict:
    parsed = _parse_ref(ref)
    entity_id = _is_id(parsed)
    try:
        if entity_id is not None:
            entity = await client.get_entity(entity_id)
        else:
            entity = await client.get_entity(parsed)
    except Exception as exc:
        return {"ok": False, "error": f"cannot resolve: {exc}", "error_code": "resolve"}

    # Reclassify using the same dialog rules (channels/groups only).
    class DialogStub:
        def __init__(self, e):
            self.entity = e
            self.id = getattr(e, "id", None)
            self.name = getattr(e, "title", None) or getattr(e, "first_name", None)
            self.is_user = bool(getattr(e, "bot", None) is not None or
                                (hasattr(e, "user") and getattr(e, "user", None)))
            self.is_group = bool(getattr(e, "megagroup", False) or getattr(e, "gigagroup", False))
            self.is_channel = bool(getattr(e, "broadcast", False))

    stub = DialogStub(entity)
    kind = sources.classify_dialog(stub)
    if kind is None:
        return {"ok": False, "error": "это не канал и не группа",
                "error_code": "not_a_source"}

    cid = int(entity.id)
    existing = None
    if db_lock is not None:
        with db_lock:
            existing = database.assignment_for(cid)
    title = getattr(entity, "title", None) or getattr(entity, "first_name", None) or str(cid)
    username = getattr(entity, "username", None)
    result = {"ok": True, "id": cid, "title": title, "username": username,
              "kind": kind.value, "already_assigned": existing is not None,
              "category_id": existing}
    if db_lock is not None:
        with db_lock:
            database.audit("source.resolve", target=str(cid),
                           detail=("channel" if kind.value == "channel" else "group"))
    return result
