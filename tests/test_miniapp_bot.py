"""3.9.0 / FR-10 §5 regression: embedded Mini App launcher bot (offline).

No network: the Bot API is faked (a shared recorder the bot's client factory
returns), so we verify the real /start routing, the Mini App button payload,
and the launcher-message deletion on successful auth -- the exact behaviours
FR-10 §5 requires.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core import miniapp_bot as mb


# -- fakes -------------------------------------------------------------------
class _FakeAccess:
    def __init__(self, granted=()):
        self.granted = set(granted)
    def is_access_granted(self, uid, *, now=None):
        return uid in self.granted


class _Resp:
    def __init__(self, payload):
        self._p = payload
    def raise_for_status(self):
        pass
    def json(self):
        return self._p


class _FakeClient:
    """Shared recorder. Every call to the bot's client factory returns THIS
    instance, so all getUpdates/sendMessage/deleteMessage calls accumulate."""
    def __init__(self, updates=()):
        self.sent = []
        self.deleted = []
        self.updates = list(updates)
        self._mid = 100
    async def __aenter__(self):
        return self
    async def __aexit__(self, *a):
        return False
    async def post(self, url, json=None, timeout=None):
        await asyncio.sleep(0)  # mimic real I/O: yield to the event loop
        if url.endswith("/getUpdates"):
            batch, self.updates = list(self.updates), []
            return _Resp({"ok": True, "result": batch})
        if url.endswith("/sendMessage"):
            self._mid += 1
            self.sent.append(json)
            return _Resp({"ok": True, "result": {"message_id": self._mid}})
        if url.endswith("/deleteMessage"):
            self.deleted.append(json)
            return _Resp({"ok": True, "result": True})
        return _Resp({"ok": False, "description": "unknown method"})


def _start_update(uid=42, chat=42, text="/start", update_id=1):
    return {"update_id": update_id,
            "message": {"chat": {"id": chat}, "from": {"id": uid},
                        "text": text, "message_id": 1}}


def _make(access, updates=()):
    rec = _FakeClient(updates=updates)
    bot = mb.MiniAppBot(token="TOK", mini_app_url="https://app.example/mini",
                        access=access, api_base="http://fake",
                        client_factory=lambda: rec, poll_timeout=0,
                        retry_delay=0.01)
    return bot, rec


def _has_miniapp_button(payload, url="https://app.example/mini"):
    rk = payload.get("reply_markup", {})
    keys = rk.get("inline_keyboard", [])
    if not keys or not keys[0]:
        return False
    return keys[0][0].get("web_app", {}).get("url") == url


# -- tests -------------------------------------------------------------------
def test_start_granted_shows_open_prompt():
    bot, rec = _make(_FakeAccess(granted=(42,)))
    asyncio.run(bot._handle(_start_update(uid=42)))
    assert len(rec.sent) == 1
    p = rec.sent[0]
    assert p["chat_id"] == 42
    assert "Откройте mymp4" in p["text"]
    assert "введите пароль" not in p["text"].lower()
    assert _has_miniapp_button(p)
    # launcher message is tracked for later deletion
    assert bot._launch[42] == (42, rec.sent[0] and 101)


def test_start_ungranted_shows_login_prompt():
    bot, rec = _make(_FakeAccess(granted=()))
    asyncio.run(bot._handle(_start_update(uid=99)))
    assert len(rec.sent) == 1
    p = rec.sent[0]
    assert "пароль" in p["text"].lower()
    assert _has_miniapp_button(p)  # button still present (gate enforces in-app)


def test_non_start_message_is_ignored():
    bot, rec = _make(_FakeAccess(granted=(42,)))
    asyncio.run(bot._handle(_start_update(text="hello")))
    asyncio.run(bot._handle(_start_update(text="/help")))
    assert rec.sent == []


def test_start_at_botname_matches():
    bot, rec = _make(_FakeAccess(granted=()))
    asyncio.run(bot._handle(_start_update(text="/start@MyMpmBot")))
    assert len(rec.sent) == 1 and _has_miniapp_button(rec.sent[0])


def test_channel_or_non_user_sender_ignored():
    bot, rec = _make(_FakeAccess(granted=(42,)))
    # no 'from' (a channel post) -> no launcher
    asyncio.run(bot._handle({"update_id": 1,
                             "message": {"chat": {"id": 5, "type": "channel"},
                                         "text": "/start"}}))
    assert rec.sent == []


def test_notify_granted_deletes_launcher():
    bot, rec = _make(_FakeAccess(granted=(42,)))
    asyncio.run(bot._handle(_start_update(uid=42)))
    assert rec.deleted == []
    bot.notify_granted(42)  # what the sync auth endpoint calls
    asyncio.run(bot._drain_deletions())
    assert len(rec.deleted) == 1
    assert rec.deleted[0]["chat_id"] == 42
    assert rec.deleted[0]["message_id"] == 101  # the launcher message id
    # deleting a user with no launcher is a no-op (no crash, no call)
    bot.notify_granted(777)
    asyncio.run(bot._drain_deletions())
    assert len(rec.deleted) == 1


def test_run_loop_processes_start_then_deletes_on_auth():
    """Full loop: /start -> launcher sent; then auth -> launcher deleted."""
    async def scenario():
        bot, rec = _make(_FakeAccess(granted=()), updates=[_start_update(uid=42)])
        loop_task = asyncio.create_task(bot.run())
        # let the loop process the queued /start and send the launcher
        for _ in range(50):
            if rec.sent:
                break
            await asyncio.sleep(0.01)
        assert rec.sent, "launcher was not sent by the loop"
        # user authenticates -> the sync endpoint calls notify_granted
        bot.notify_granted(42)
        for _ in range(50):
            if rec.deleted:
                break
            await asyncio.sleep(0.01)
        assert rec.deleted, "launcher was not deleted after auth"
        bot.stop()
        await asyncio.wait_for(asyncio.shield(loop_task), timeout=5)
    asyncio.run(scenario())


def test_stop_halts_loop():
    async def scenario():
        bot, rec = _make(_FakeAccess())
        task = asyncio.create_task(bot.run())
        await asyncio.sleep(0)  # let the task start (sets running=True)
        assert bot.running
        bot.stop()
        await asyncio.wait_for(asyncio.shield(task), timeout=5)
        assert not bot.running
    asyncio.run(scenario())


def test_singleton_hooks():
    mb.reset_for_tests()
    assert mb.get_bot() is None
    bot, rec = _make(_FakeAccess())
    mb.set_bot(bot)
    assert mb.get_bot() is bot
    bot.notify_granted(42)  # routes to the singleton
    assert 42 in bot._pending_delete
    mb.stop_bot()
    assert bot._stop.is_set()
    mb.reset_for_tests()
    assert mb.get_bot() is None
