"""3.27.4 — per-topic caption audit for forum destination chats.

Owner requirement (translated): «go into EVERY topic, look at EVERY post and
apply my description wherever it is missing». The chat-truth sweep (3.27.1) edits everything but
reports one flat number; this module walks the destination forum TOPIC BY
TOPIC and returns per-topic scanned/media/off-template/fixed counts so the
owner gets proof per topic instead of a single aggregate.

Design rules learned the hard way (see the error register):
- Telethon pagination: ``max_id`` = ids BELOW the cursor (walks DOWN),
  ``min_id`` walks UP. Topic threads are walked with ``offset_id`` +
  ``offset_date`` (the oldest message of the previous batch).
- Telethon ``messages.getHistory`` has NO topic filter; per-topic history
  comes from ``messages.GetRepliesRequest`` rooted at the topic's top
  service message (``ForumTopic.top_message``).
- Never connect a second client to the same session while the service runs:
  this module is called by the app itself through its own live client.
- Mass edit bursts cause account-wide FloodWait; the caller caps ``max_fix``
  per invocation and this module stops editing (but keeps scanning) once a
  flood error appears.
"""
from __future__ import annotations

import re
from typing import Any

_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_WS_RE = re.compile(r"\s+")


def visible_text(markdown: str) -> str:
    """Visible text of a Markdown caption (links collapse to their label).

    Telegram stores the template as Markdown but ``Message.text`` reads back
    the RENDERED text, so a raw ``== expected`` comparison never matches an
    already-fixed message.
    """
    return _WS_RE.sub(" ", _LINK_RE.sub(r"\1", markdown or "")).strip()


def _ws_collapse(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def caption_labels(markdown: str) -> list[str]:
    """Visible labels of the template, links collapsed to their label.

    A rendered Telegram caption may interleave URLs between the labels
    (the share URL is often shown as visible text), so an exact
    whole-template substring match never hits. The robust check is: every
    visible label of the template is present in the message text.
    """
    plain = _LINK_RE.sub(lambda m: m.group(1), markdown or "")
    labels = [x for x in (_ws_collapse(p) for p in plain.split("\n")) if x]
    # Collapse runs again in case a label line still had markup artefacts.
    return labels


def format_ok(text: str | None, entities: list | None = None) -> bool:
    """3.27.9: True when the caption shows NO raw markup or visible URLs.

    A correctly HTML-formatted caption renders every template link as a
    clickable anchor: the URL lives inside the entity and never appears in
    the visible text. Owner report: «где-то не применилось форматирование
    текста и гиперссылки отображаются обычными ссылками» — those messages
    carry literal ``https://…`` or Markdown ``](url)`` in their text.

    3.27.10: pass the RAW text field (``Message.message``) plus its
    ``entities``. Telethon's default ``parse_mode='markdown'`` makes the
    custom ``Message.text`` UNPARSE entities back into ``[label](url)``
    markdown — classifying on ``.text`` flagged every healthy anchored
    caption as broken (prod evidence: 60/60 edits answered
    MessageNotModifiedError for already-anchored messages). With entities
    supplied, a visible URL covered by a TextUrl/Url entity is HEALTHY
    (clickable); only uncovered URLs or raw ``]( `` markup are broken.
    """
    t = text or ""
    if ("](" in t) or ("**" in t):
        return False
    if "http" not in t.lower():
        return True
    if entities is None:  # legacy behaviour: any visible URL is broken
        return False
    spans = []
    for e in entities:
        name = type(e).__name__
        if name in ("MessageEntityTextUrl", "MessageEntityUrl"):
            spans.append((int(e.offset), int(e.offset) + int(e.length)))
    for i, _ in enumerate(t):
        if t[i:i + 4].lower() != "http":
            continue
        if not any(a <= i < b for a, b in spans):
            return False
    return True


def raw_caption(m: Any) -> tuple[str, list]:
    """3.27.10: the RAW caption text + entities of a scanned message.

    ``m.message`` is the stored string (labels only when links are proper
    entities); ``m.text`` would UNPARSE entities through the client's
    default markdown parse mode and re-inject URLs into the text.
    """
    raw = getattr(m, "message", None)
    if not isinstance(raw, str):
        raw = getattr(m, "text", None) or ""
    ents = getattr(m, "entities", None) or []
    return raw, list(ents)


def caption_ok(text: str | None, expected_md: str) -> bool:
    """True when ``text`` carries the owner template (rendered form).

    Checks every visible line/label of the template, not an exact substring
    (production finding 3.27.6c: rendered captions interleave URLs, so a
    strict ``want in got`` flagged 100% of good messages as off-template).
    """
    if not text:
        return False
    got = _ws_collapse(text)
    if not got:
        return False
    checks = caption_labels(expected_md)
    if not checks:
        want = _ws_collapse(visible_text(expected_md))
        return bool(want) and want in got
    return all(label in got for label in checks)


def _collapse(value: str | None) -> str:
    return _WS_RE.sub(" ", value or "").strip()


async def list_topics(client: Any, chat: Any, *, max_topics: int = 0) -> list:
    """Forum topics of ``chat`` (deleted/serviced ones excluded)."""
    from telethon.tl import functions

    peer = await client.get_input_entity(chat)
    topics: list = []
    offset_id = 0
    offset_date = None
    for _ in range(50):  # hard page cap — a forum cannot have 5000 topics
        res = await client(functions.messages.GetForumTopicsRequest(
            peer=peer, offset_date=offset_date, offset_id=offset_id,
            offset_topic=0, limit=100))
        chunk = [t for t in (getattr(res, "topics", None) or [])
                 if getattr(t, "title", None) is not None]
        if not chunk:
            break
        topics.extend(chunk)
        if len(chunk) < 100:
            break
        last = chunk[-1]
        offset_id = int(getattr(last, "top_message", 0) or 0)
        offset_date = getattr(last, "date", None)
        if max_topics and len(topics) >= max_topics:
            break
    if max_topics:
        topics = topics[:max_topics]
    return topics


async def audit_topic(client: Any, chat: Any, topic: Any, expected_md: str,
                      edit_html: str, *, max_scan: int, max_fix: int,
                      ) -> dict:
    """Scan one topic; optionally repair off-template media captions."""
    from telethon.tl import functions

    title = str(getattr(topic, "title", "") or "")
    top_id = int(getattr(topic, "top_message", 0) or 0)
    peer = await client.get_input_entity(chat)
    out = {"id": int(getattr(topic, "id", 0) or 0), "title": title,
           "scanned": 0, "media": 0, "off_template": 0, "off_format": 0,
           "fixed": 0, "flood_stopped": False, "error": None,
           "samples": []}
    offset_id = 0
    offset_date = None
    flooded = False
    # Production finding (3.27.6b): several real topics answer
    # ``TOPIC_ID_INVALID`` when the thread is rooted at ``top_message``
    # (General, recreated topics). Retry once with the topic id itself
    # before giving up — the cost is one failed RPC.
    tid = int(getattr(topic, "id", 0) or 0)
    roots = [top_id] + ([tid] if tid and tid != top_id else [])
    root_idx = 0
    while out["scanned"] < max_scan:
        limit = min(100, max_scan - out["scanned"])
        try:
            res = await client(functions.messages.GetRepliesRequest(
                peer=peer, msg_id=roots[root_idx], offset_id=offset_id,
                offset_date=offset_date, add_offset=0, limit=limit,
                max_id=0, min_id=0, hash=0))
        except Exception as exc:
            if (root_idx == 0 and len(roots) > 1
                    and "TOPIC_ID_INVALID" in str(exc)):
                root_idx = 1
                continue  # retry with the topic-id root
            out["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            break
        msgs = list(getattr(res, "messages", None) or [])
        if not msgs:
            break
        for m in msgs:
            out["scanned"] += 1
            if getattr(m, "media", None) is None:
                continue
            out["media"] += 1
            # Raw ``client(request)`` returns TL Message objects whose
            # caption field is ``.message``; only the custom client helpers
            # expose ``.text`` (production finding 3.27.6e: reading ``.text``
            # here saw empty captions and flagged every message).
            # 3.27.10: classify on the RAW text field + entities. The
            # custom ``.text`` UNPARSES link entities back into markdown
            # (client default parse_mode), which made every healthy
            # anchored caption look broken and every repair edit answer
            # MessageNotModifiedError.
            mtext, ments = raw_caption(m)
            if caption_ok(mtext, expected_md) and format_ok(mtext, ments):
                continue
            if caption_ok(mtext, expected_md):
                out["off_format"] += 1  # labels there, URL visible as text
            else:
                out["off_template"] += 1
            if len(out["samples"]) < 5:  # 3.27.6d: first bad texts
                out["samples"].append(
                    {"id": int(m.id),
                     "text": str(mtext or "")[:240]})
            if max_fix <= 0 or flooded or out["fixed"] >= max_fix:
                continue
            try:
                await client.edit_message(chat, int(m.id), text=edit_html,
                                          parse_mode="HTML")
                out["fixed"] += 1
            except Exception as exc:
                if "not modified" in str(exc).lower():
                    out["fixed"] += 1  # already carries the template
                elif "flood" in type(exc).__name__.lower():
                    flooded = True
                    out["flood_stopped"] = True
                else:
                    out["error"] = f"edit {m.id}: {str(exc)[:100]}"
        if len(msgs) < limit:
            break
        last = msgs[-1]
        offset_id = int(getattr(last, "id", 0) or 0)
        offset_date = getattr(last, "date", None)
        if offset_id <= 0:
            break
    return out


async def audit_forum(client: Any, chat: Any, expected_md: str,
                      edit_html: str, *, max_scan_per_topic: int = 400,
                      max_fix: int = 0, max_topics: int = 0) -> dict:
    """Per-topic audit+repair over the whole destination forum."""
    peer_is_forum = True
    try:
        entity = await client.get_entity(chat)
        peer_is_forum = bool(getattr(entity, "forum", False))
    except Exception:
        pass
    topics = await list_topics(client, chat, max_topics=max_topics)
    results = []
    if not topics and not peer_is_forum:
        return {"ok": True, "forum": False, "topics": [],
                "totals": _totals([]),
                "note": "destination chat is not a forum"}
    for topic in topics:
        results.append(await audit_topic(
            client, chat, topic, expected_md, edit_html,
            max_scan=max_scan_per_topic, max_fix=max_fix))
    totals = _totals(results)
    return {"ok": True, "forum": peer_is_forum, "topics": results,
            "totals": totals}


def _totals(results: list) -> dict:
    return {
        "topics": len(results),
        "scanned": sum(r["scanned"] for r in results),
        "media": sum(r["media"] for r in results),
        "off_template": sum(r["off_template"] for r in results),
        "off_format": sum(r.get("off_format", 0) for r in results),
        "fixed": sum(r["fixed"] for r in results),
        "errors": sum(1 for r in results if r["error"]),
        "flood_stopped": any(r["flood_stopped"] for r in results),
    }


__all__ = [
    "audit_forum",
    "audit_topic",
    "caption_labels",
    "caption_ok",
    "format_ok",
    "list_topics",
    "raw_caption",
    "visible_text",
]