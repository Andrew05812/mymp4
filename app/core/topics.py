"""FR-08 Topics — first-class routing destinations (mymp4 3.10.0).

A **Topic** is a named, enable/disable-able destination that owns its own
content-type policy (reusing ``rules.RuleConfig`` + ``rules.evaluate``),
source/category scope filters, a priority and a Telegram target
(``chat_id`` + optional forum ``topic_id``).

Design guarantees (see ``docs/qa/3.10.0``):

* **ADDITIVE + OPT-IN.** ``routing_mode`` is ``"legacy"`` by default, which
  preserves the historical single-target-chat + category-topic behaviour
  exactly. ``"topics"`` enables Topic routing. Legacy installs are unchanged
  until the operator opts in.
* **PREVIEW == SEND.** :func:`preview_topic` and the processor routing both
  call the *same* ``rules.evaluate()`` + ``rules.apply_caption()`` on the
  *same* ``RuleConfig`` — so the preview is byte-for-byte what gets delivered.
* **ALBUMS STAY INTACT.** An album is routed as a single unit (one send per
  destination), never split into per-file sends.
* **NO DUPLICATES.** A post is routed to a ``(chat_id, topic_id)`` destination
  at most once, even if several Topics resolve to it.
* **HISTORY PRESERVED.** Deleting or disabling a Topic never touches
  ``posts`` / ``post_items`` / ``sent`` / ``queue`` history.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

from app.core.rules import (
    ALL_TYPES,
    RuleConfig,
    apply_caption,
    caption_vars,
    evaluate,
)

# Policy fields — exactly the content-type / numeric / keyword / caption fields
# of RuleConfig. Stored flat on the topics row; None means "inherit the
# RuleConfig default".
POLICY_FIELDS = (
    "allow_video", "allow_video_note", "allow_animation", "allow_photo",
    "allow_document", "allow_album", "allow_text", "allow_link", "min_duration", "max_duration", "min_size",
    "max_size", "min_resolution", "max_resolution", "include_keywords",
    "exclude_keywords", "keyword_mode", "caption_mode", "caption_template",
    "file_exts", "file_mimes",
)

_BOOL_POLICY = ("allow_video", "allow_video_note", "allow_animation",
                "allow_photo", "allow_document", "allow_album", "allow_text",
                "allow_link")
_INT_POLICY = ("min_duration", "max_duration", "min_size", "max_size",
               "min_resolution", "max_resolution")

ROUTING_LEGACY = "legacy"
ROUTING_TOPICS = "topics"
VALID_ROUTING = (ROUTING_LEGACY, ROUTING_TOPICS)


@dataclass
class Topic:
    id: int
    name: str
    enabled: bool = True
    chat_id: int | None = None          # None -> default TARGET_CHAT
    topic_id: int | None = None         # forum thread reply_to (None -> no reply)
    priority: int = 0
    source_ids: list = field(default_factory=list)     # empty -> all sources
    category_ids: list = field(default_factory=list)   # empty -> all categories
    policy: RuleConfig = field(default_factory=RuleConfig)
    created_at: float | None = None
    updated_at: float | None = None

    @property
    def destination(self) -> tuple:
        """The concrete Telegram destination (chat, forum-topic)."""
        return (self.chat_id, self.topic_id)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["policy"] = self.policy.to_dict()
        return d


def policy_from_dict(d: dict) -> RuleConfig:
    """Build a RuleConfig from a flat policy dict (unknown keys ignored,
    None values fall back to RuleConfig defaults)."""
    kwargs = {}
    for k in POLICY_FIELDS:
        if k in d and d[k] is not None:
            v = d[k]
            if k in _BOOL_POLICY:
                v = bool(v)
            elif k in _INT_POLICY:
                v = int(v)
            kwargs[k] = v
    return RuleConfig(**kwargs)


def policy_to_dict(policy: RuleConfig) -> dict:
    """Flatten a RuleConfig to a policy dict (booleans as 0/1, None kept)."""
    d = policy.to_dict()
    for k in _BOOL_POLICY:
        d[k] = 1 if d.get(k) else 0
    return d


def _parse_ids(raw) -> list:
    """Parse a JSON array column (or list) into a list of ints (empty -> [])."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = raw
    else:
        try:
            items = json.loads(raw)
        except (ValueError, TypeError):
            return []
    out = []
    for x in items or []:
        try:
            out.append(int(x))
        except (ValueError, TypeError):
            continue
    return out


def topic_from_row(row) -> Topic:
    """Build a Topic from a sqlite3.Row of the `topics` table."""
    policy = policy_from_dict({k: row[k] for k in POLICY_FIELDS})
    return Topic(
        id=int(row["id"]), name=row["name"], enabled=bool(row["enabled"]),
        chat_id=row["chat_id"], topic_id=row["topic_id"],
        priority=int(row["priority"] or 0),
        source_ids=_parse_ids(row["source_ids"]),
        category_ids=_parse_ids(row["category_ids"]),
        policy=policy, created_at=row["created_at"], updated_at=row["updated_at"],
    )


# -- scope (source/category) matching -----------------------------------------

def topic_matches_scope(topic: Topic, source_id: int,
                        category_id) -> tuple:
    """Return ``(matches, reason)`` for the source/category scope filters.
    An empty filter list means "no restriction" (match everything)."""
    if topic.source_ids and int(source_id) not in [int(x) for x in topic.source_ids]:
        return False, "источник не входит в фильтры топика"
    if topic.category_ids:
        if category_id is None or int(category_id) not in [int(x) for x in topic.category_ids]:
            return False, "категория не входит в фильтры топика"
    return True, None


# -- content-type compatibility (SAME gate as the send path) ------------------

def topic_compatible(topic: Topic, media_type: str, meta: dict,
                     text: str) -> tuple:
    """``(allowed, reason)`` via the identical gate the send path uses."""
    return evaluate(topic.policy, media_type, meta, text)


def route_topics(topics: list, source_id: int, category_id,
                 media_type: str, meta: dict, text: str) -> list:
    """Route a post to matching ENABLED topics.

    Returns one record per DISTINCT destination, ordered by ``priority``
    (desc) then ``id``. Each record is::

        {"topic_id", "chat_id", "topic_forum_id", "reason"}

    where ``reason is None`` means the post **is** allowed to that destination,
    and a string means it was considered but rejected (diagnostics). Duplicate
    ``(chat_id, topic_id)`` destinations are collapsed (the highest-priority
    Topic winning).
    """
    out = []
    seen = set()
    ranked = sorted((t for t in topics if t.enabled),
                    key=lambda t: (-t.priority, t.id))
    for t in ranked:
        in_scope, _ = topic_matches_scope(t, source_id, category_id)
        if not in_scope:
            continue
        allowed, reason = topic_compatible(t, media_type, meta, text)
        dest = t.destination
        if dest in seen:
            continue
        seen.add(dest)
        out.append({
            "topic_id": t.id,
            "chat_id": t.chat_id,
            "topic_forum_id": t.topic_id,
            "reason": None if allowed else reason,
        })
    return out


def allowed_destinations(route: list) -> list:
    """Only the destinations the post actually goes to (``reason is None``)."""
    return [r for r in route if r.get("reason") is None]


# -- preview (reuses the same evaluate + apply_caption as send) ---------------

def preview_types(topic: Topic, meta: dict, text: str) -> dict:
    """Per content-type verdict for the UI compatibility matrix."""
    return {t: {"allowed": evaluate(topic.policy, t, meta, text)[0],
                "reason": evaluate(topic.policy, t, meta, text)[1]}
            for t in ALL_TYPES}


def preview_caption(topic: Topic, original: str, *, vars_: dict | None = None,
                    source_title: str = "",
                    source_username: str = "", category: str = "",
                    date: str = "", time: str = "") -> str:
    """Render the caption EXACTLY as the send path would (same apply_caption).

    Accepts either a ready-made template ``vars_`` dict (what the processor's
    ``_caption_context`` builds — 3.10.1: keeps preview and send on ONE set of
    values) or individual fields for the lightweight preview endpoints.
    """
    if vars_ is None:
        link = "https://t.me/" + source_username if source_username else ""
        vars_ = caption_vars(
            source_title=source_title, source_username=source_username,
            date=date, time=time, original_caption=original,
            category=category, source_link=link)
    return apply_caption(topic.policy, original, vars_)
