"""Build safe, honest Telegram deep links (3.7.0).

We must never fabricate a link that *looks* right but does not actually open
the message. Rules:

- Public channel/group with a username:  https://t.me/<username>/<msg_id>
- Public channel with a numeric id:      https://t.me/c/<chat_id>/<msg_id>
  (only for channel supergroups where t.me/c is valid; these open for members)
- Private group / no known public handle: we cannot build a reliable web link,
  so we return None and the UI falls back to opening the object inside the Mini
  App (or shows "open in Telegram" guidance). We do NOT invent a URL.

A returned value is always a dict with an optional `url` and a `reason`
explaining the fallback, so the UI can render an honest state.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TgLink:
    url: str | None
    reason: str = ""
    # enough to let the UI open the in-app object as a fallback
    source_id: int | None = None
    origin_chat: int | None = None
    origin_msg_id: int | None = None

    def to_dict(self) -> dict:
        return {"url": self.url, "reason": self.reason,
                "source_id": self.source_id, "origin_chat": self.origin_chat,
                "origin_msg_id": self.origin_msg_id}


def message_link(*, chat_id: int, msg_id: int, username: str | None = None,
                 source_id: int | None = None) -> TgLink:
    """Build a Telegram web link for a specific message, or an honest fallback.

    `username` is the public @username of the chat when known (it is the only
    input that yields a reliably openable message link). Numeric chat ids are
    only usable for the `t.me/c/` channel form, which opens for members.
    """
    if username:
        user = username.lstrip("@").strip()
        if user and not user.startswith("_"):  # avoid t.me/_private forms
            return TgLink(url=f"https://t.me/{user}/{msg_id}",
                          source_id=source_id, origin_chat=chat_id,
                          origin_msg_id=msg_id)
    # Channel supergroups expose t.me/c/<id>. 3.15.3 BUGFIX: the <id> in
    # t.me/c/ is the INTERNAL id — the '-100' prefix must be STRIPPED
    # (-1001234567890 -> t.me/c/1234567890). 3.15.4 BUGFIX (owner: «приватные
    # каналы и группы всё ещё не кликабельны»): the old guard `chat_id < -1e15`
    # only matched 16+ digit ids, while REAL channel ids are -100 + 9..13
    # digits (e.g. -1002123508241) — every such link fell through to the
    # «no public handle» fallback. Detect the '-100' SUPERGROUP prefix by
    # shape instead: '100' prefix and >= 12 digits total (legacy basic groups
    # are at most 10 digits and never take the t.me/c/ form).
    if isinstance(chat_id, int) and chat_id < 0:
        internal = str(-chat_id)
        if internal.startswith("100") and len(internal) >= 12:
            internal = internal[3:]
            return TgLink(url=f"https://t.me/c/{internal}/{msg_id}",
                          reason="channel link; opens for members",
                          source_id=source_id, origin_chat=chat_id,
                          origin_msg_id=msg_id)
    # Otherwise we cannot guarantee the link opens the right message.
    return TgLink(url=None,
                  reason="no public handle; open in-app or from Telegram",
                  source_id=source_id, origin_chat=chat_id,
                  origin_msg_id=msg_id)


def channel_link(username: str | None, chat_id: int | None = None) -> TgLink:
    """Link to a channel/group (no specific message).

    3.15.9 (owner: private sources in the sources tab do not open): a
    private channel/group is NOT link-less — for MEMBERS the
    `t.me/c/<internal>` form opens the chat (the same shape Telegram's own
    «copy link» produces). The '-100' SUPERGROUP prefix is stripped by
    shape, exactly like message_link (3.15.3/3.15.4 bugfixes).
    """
    if username:
        user = username.lstrip("@").strip()
        if user:
            return TgLink(url=f"https://t.me/{user}")
    if isinstance(chat_id, int) and chat_id < 0:
        internal = str(-chat_id)
        if internal.startswith("100") and len(internal) >= 12:
            internal = internal[3:]
        # 3.15.10: real chat ids are >= 8 digits after the -100 strip;
        # tiny ids (-1, -123) are test artifacts and stay link-less.
        # LEGACY basic groups (short negative ids like -5368194084) use
        # the bare number as the internal id — members get t.me/c/<id>
        # too (3.15.9 only covered -100...; prod holds 4 such sources
        # and their rows were STILL dead clicks).
        if len(internal) >= 8 and internal.isdigit():
            return TgLink(url=f"https://t.me/c/{internal}",
                          reason="channel link; opens for members",
                          origin_chat=chat_id)
    return TgLink(url=None, reason="no public handle", origin_chat=chat_id)
