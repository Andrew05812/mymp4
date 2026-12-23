"""Tests for safe Telegram deep-link building (3.7.0).

The key guarantee: we never fabricate a link that looks valid but will not
open the right object. Unknown/private handles return an honest fallback.
"""
from __future__ import annotations

from app.core.links import channel_link, message_link


def test_public_username_message_link():
    r = message_link(chat_id=-100, msg_id=123, username="@chan", source_id=7)
    assert r.url == "https://t.me/chan/123"
    assert r.source_id == 7 and r.origin_msg_id == 123


def test_numeric_channel_super_group_link():
    cid = -1001234567890123456  # channel supergroup id convention
    r = message_link(chat_id=cid, msg_id=99)
    # 3.15.3: t.me/c/ uses the INTERNAL id — the '-100' prefix is stripped.
    # (The old assertion pinned the BUGGY t.me/c/1001... form that opens
    # nowhere; that was a root cause of «гиперпереходы не работают».)
    assert r.url == "https://t.me/c/1234567890123456/99"
    assert "opens for members" in r.reason


def test_private_group_no_handle_falls_back():
    r = message_link(chat_id=-1001234567, msg_id=5, source_id=2)
    assert r.url is None
    assert r.reason  # honest explanation
    assert r.source_id == 2  # UI can open in-app instead


def test_private_username_not_invented():
    # t.me/_private-style handles are not reliably openable
    r = message_link(chat_id=-100, msg_id=5, username="@_abc_123")
    assert r.url is None


def test_channel_link():
    assert channel_link("@chan").url == "https://t.me/chan"
    assert channel_link(None, -1).url is None


def test_link_serializable():
    d = message_link(chat_id=-100, msg_id=1, username="@x").to_dict()
    assert set(d) == {"url", "reason", "source_id", "origin_chat", "origin_msg_id"}
