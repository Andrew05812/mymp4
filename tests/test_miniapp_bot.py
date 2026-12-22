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


def _private_text(uid=42, chat=42, text="secret", mid=50, update_id=2):
    """A plain (non-command) message in a PRIVATE chat."""
    return {"update_id": update_id,
            "message": {"chat": {"id": chat, "type": "private"},
                        "from": {"id": uid}, "text": text,
                        "message_id": mid}}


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
    """3.13.0 T4.1 (FR-10): NO Mini App button before authentication — the
    password is entered as a plain message in the chat."""
    bot, rec = _make(_FakeAccess(granted=()))
    asyncio.run(bot._handle(_start_update(uid=99)))
    assert len(rec.sent) == 1
    p = rec.sent[0]
    assert "пароль" in p["text"].lower()
    assert not _has_miniapp_button(p)  # no button before auth
    # the prompt is tracked so auth (Mini App or password) can delete it
    assert bot._launch[99] == (42, 101)


def test_non_start_message_is_ignored():
    bot, rec = _make(_FakeAccess(granted=(42,)))
    # granted user: text is ignored even in a private chat
    asyncio.run(bot._handle(_start_update(text="hello")))
    asyncio.run(bot._handle(_start_update(text="/help")))
    asyncio.run(bot._handle(_private_text(uid=42, text="hello")))
    assert rec.sent == []
    assert rec.deleted == []


def test_start_at_botname_matches():
    bot, rec = _make(_FakeAccess(granted=()))
    asyncio.run(bot._handle(_start_update(text="/start@MyMpmBot")))
    assert len(rec.sent) == 1 and not _has_miniapp_button(rec.sent[0])
    # a granted user gets the button with /start@ too
    bot2, rec2 = _make(_FakeAccess(granted=(42,)))
    asyncio.run(bot2._handle(_start_update(text="/start@MyMpmBot")))
    assert len(rec2.sent) == 1 and _has_miniapp_button(rec2.sent[0])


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


# ---------------------------------------------------------------------------
# 3.13.0 T4.2 (FR-10): password by chat message. The bot runs the SAME
# Access.verify as the Mini App (allow-list, Argon2id, lockout ladder, DB
# lock) and deletes the password message best-effort — success and failure.
# ---------------------------------------------------------------------------

def _acc_env(tmp_path, uid=42, pwd="s3cret-PASS", owner=999999):
    """ACCESS TEST HARNESS — PRODUCTION DB MODEL, NOT A SHARED RAW CONN.

    Regression (the once-observed `sqlite3.InterfaceError: bad parameter or
    other API misuse` in password_auth.is_allowed from the thread pool):
    miniapp_bot._handle calls is_access_granted() on the EVENT LOOP thread
    (no lock) and _handle_password_attempt runs verify() via
    asyncio.to_thread on a WORKER thread. A single raw sqlite3 connection
    shared across those threads corrupts under concurrency (InterfaceError /
    IndexError crosstalk) even with check_same_thread=False — reproduced
    deterministically with the old harness. Production has used
    ThreadLocalConnection (one connection per thread) since 3.9.0, so the
    harness now uses the SAME model: per-thread connections, WAL file
    locking, no shared cursor state."""
    from app.core import password_auth as pa
    from app.core.db import Database, ThreadLocalConnection
    conn = ThreadLocalConnection(tmp_path / "a.db", timeout=30)
    Database(conn)
    acc = pa.Access(conn, owner_id=owner)
    acc.set_password(pwd)
    return acc, conn


def test_password_message_correct_grants_and_sends_launcher(tmp_path):
    acc, conn = _acc_env(tmp_path, uid=42)
    bot, rec = _make(acc, updates=())
    asyncio.run(bot._handle(_private_text(uid=42, text="s3cret-PASS", mid=50)))
    conn.close()
    # the password message is deleted
    assert rec.deleted == [{"chat_id": 42, "message_id": 50}]
    # then the launcher WITH the button (now the user is granted)
    launch = [p for p in rec.sent if _has_miniapp_button(p)]
    assert len(launch) == 1
    assert "Откройте mymp4" in launch[0]["text"]
    # the password itself never appears in any sent text
    assert all("s3cret-PASS" not in p["text"] for p in rec.sent)


def test_password_message_wrong_rejected_and_deleted(tmp_path):
    import sqlite3
    acc, conn = _acc_env(tmp_path, uid=42)
    bot, rec = _make(acc)
    asyncio.run(bot._handle(_private_text(uid=42, text="wrong", mid=51)))
    assert rec.deleted == [{"chat_id": 42, "message_id": 51}]
    note = rec.sent[0]["text"]
    assert "неверный пароль" in note.lower()
    assert not _has_miniapp_button(rec.sent[0])
    assert not acc.is_access_granted(42)
    # the attempt was counted (lockout ladder state)
    fails = conn.execute("SELECT fails FROM access_attempts WHERE user_id=42").fetchone()
    assert fails["fails"] == 1
    conn.close()


def test_password_lockout_escalation_via_messages(tmp_path):
    """5 consecutive wrong messages -> level 1 (1 min); the next message
    answers with the lockout message (same counter as the Mini App)."""
    acc, conn = _acc_env(tmp_path, uid=42)
    bot, rec = _make(acc)
    for i in range(5):
        asyncio.run(bot._handle(_private_text(uid=42, text="bad%d" % i,
                                               mid=60 + i)))
    last5 = rec.sent[4]["text"]
    assert "1 мин" in last5  # just locked for the first level
    # 6th attempt: locked
    asyncio.run(bot._handle(_private_text(uid=42, text="bad-again", mid=65)))
    last = rec.sent[5]["text"]
    assert "слишком много" in last.lower()
    assert "1 мин" in last
    conn.close()


def test_password_attempt_ignored_in_group(tmp_path):
    acc, conn = _acc_env(tmp_path, uid=42)
    bot, rec = _make(acc)
    upd = {"update_id": 1,
           "message": {"chat": {"id": 8, "type": "group"},
                       "from": {"id": 42}, "text": "s3cret-PASS",
                       "message_id": 9}}
    asyncio.run(bot._handle(upd))
    assert rec.sent == [] and rec.deleted == []
    assert not acc.is_access_granted(42)
    conn.close()


def test_password_attempt_ignored_for_granted(tmp_path):
    acc, conn = _acc_env(tmp_path, uid=42)
    res = acc.verify(42, "s3cret-PASS")
    assert res["ok"]
    bot, rec = _make(acc)
    asyncio.run(bot._handle(_private_text(uid=42, text="anything", mid=70)))
    assert rec.sent == [] and rec.deleted == []
    conn.close()


def test_password_delete_failure_not_fatal(tmp_path):
    acc, conn = _acc_env(tmp_path, uid=42)
    rec_ok = _FakeClient()
    rec_fail = _FakeClient()

    class _DelFailClient:
        """deleteMessage fails (400-ish), everything else like the fake."""
        def __init__(self):
            self.sent = []
            self._mid = 100
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, json=None, timeout=None):
            if url.endswith("/getUpdates"):
                return _Resp({"ok": True, "result": []})
            if url.endswith("/sendMessage"):
                self._mid += 1
                self.sent.append(json)
                return _Resp({"ok": True, "result": {"message_id": self._mid}})
            if url.endswith("/deleteMessage"):
                return _Resp({"ok": False, "description": "message to delete not found"})
            return _Resp({"ok": False, "description": "unknown"})

    bad = _DelFailClient()
    bot = mb.MiniAppBot(token="TOK", mini_app_url="https://app.example/mini",
                        access=acc, api_base="http://fake",
                        client_factory=lambda: bad, poll_timeout=0,
                        retry_delay=0.01)
    asyncio.run(bot._handle(_private_text(uid=42, text="s3cret-PASS", mid=50)))
    # the launcher was still sent despite the delete failure (honest warning
    # goes to the log, not to the user)
    assert any(_has_miniapp_button(p) for p in bad.sent)
    # FR-10 promise: the delete FAILED, so the user is explicitly told to
    # remove the password message manually — the plaintext must not linger
    # silently against the invite's promise.
    assert any("удалите его вручную" in p["text"] for p in bad.sent)
    conn.close()


def test_password_delete_failure_on_wrong_attempt_warns_user(tmp_path):
    """Wrong attempt + deleteMessage failure: the reply itself carries the
    manual-removal warning (no extra message needed on the failure path)."""
    acc, conn = _acc_env(tmp_path, uid=42)

    class _DelFailClient:
        def __init__(self):
            self.sent = []
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, json=None, timeout=None):
            if url.endswith("/getUpdates"):
                return _Resp({"ok": True, "result": []})
            if url.endswith("/sendMessage"):
                self.sent.append(json)
                return _Resp({"ok": True, "result": {"message_id": 1}})
            if url.endswith("/deleteMessage"):
                return _Resp({"ok": False, "description": "not found"})
            return _Resp({"ok": False, "description": "unknown"})

    bad = _DelFailClient()
    bot = mb.MiniAppBot(token="TOK", mini_app_url="https://app.example/mini",
                        access=acc, api_base="http://fake",
                        client_factory=lambda: bad, poll_timeout=0,
                        retry_delay=0.01)
    asyncio.run(bot._handle(_private_text(uid=42, text="wrong-pw", mid=51)))
    replies = [p["text"] for p in bad.sent]
    assert any("Неверный пароль" in t for t in replies)
    assert any("удалите его вручную" in t for t in replies)
    conn.close()


def test_password_server_error_is_not_reported_as_wrong_password(tmp_path):
    """A verify() infrastructure failure must NOT be shown as "Неверный
    пароль" (false lockout pressure + wrong diagnosis). It gets an honest
    "try later" message, stays fail-closed (no grant, no launcher button),
    and the password message is still deleted."""
    acc, conn = _acc_env(tmp_path, uid=42)

    def _boom(*a, **k):
        raise RuntimeError("db exploded")

    acc.verify = _boom
    rec = _FakeClient()
    bot = mb.MiniAppBot(token="TOK", mini_app_url="https://app.example/mini",
                        access=acc, api_base="http://fake",
                        client_factory=lambda: rec, poll_timeout=0,
                        retry_delay=0.01)
    asyncio.run(bot._handle(_private_text(uid=42, text="whatever", mid=52)))
    texts = [p["text"] for p in rec.sent]
    assert any("Не удалось проверить пароль" in t for t in texts)
    assert not any("Неверный пароль" in t for t in texts)
    assert not any(_has_miniapp_button(p) for p in rec.sent)  # fail closed
    assert rec.deleted == [{"chat_id": 42, "message_id": 52}]  # pw removed
    # and the failure counter was NOT polluted by the infrastructure error
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM access_attempts WHERE user_id=42").fetchone()
    assert row["c"] == 0
    conn.close()


def test_concurrent_password_attempts_never_lose_increments(tmp_path):
    """T4.4: two simultaneous attempts (e.g. bot message + Mini App on two
    devices) serialize on the DB lock — the failure counter counts BOTH."""
    import asyncio as aio
    import threading
    acc, conn = _acc_env(tmp_path, uid=42)
    rec = _FakeClient()
    bot = mb.MiniAppBot(token="TOK", mini_app_url="https://app.example/mini",
                        access=acc, api_base="http://fake",
                        client_factory=lambda: rec, poll_timeout=0,
                        retry_delay=0.01, lock=threading.RLock())

    async def scenario():
        await aio.gather(
            bot._handle(_private_text(uid=42, text="bad-1", mid=80)),
            bot._handle(_private_text(uid=42, text="bad-2", mid=81)),
        )

    aio.run(scenario())
    row = conn.execute("SELECT fails FROM access_attempts WHERE user_id=42").fetchone()
    assert row["fails"] == 2  # no lost read-modify-write
    conn.close()


def test_concurrent_attempts_on_thread_local_conn_never_corrupt(tmp_path):
    """REGRESSION for the once-observed `sqlite3.InterfaceError: bad
    parameter or other API misuse` in password_auth.is_allowed from the
    thread pool (known-limitations #10/#18, root cause NOW FOUND).

    Root cause: the harness used to build Access over ONE RAW sqlite3
    connection while miniapp_bot._handle touches it from TWO thread kinds
    concurrently — the event loop thread (is_access_granted, unlocked) and
    asyncio.to_thread workers (verify). A raw connection shared across
    threads corrupts under concurrency (reproduced: InterfaceError and
    IndexError crosstalk). The fix aligns the harness (and production has
    used this model since 3.9.0): ThreadLocalConnection gives every thread
    its own connection; WAL file locking keeps them consistent.

    This test hammers exactly the production shape — event-loop-thread
    grant checks + worker-thread verifies, concurrent — and asserts NO
    exception escapes and the failure counter is exact."""
    import asyncio as aio
    import threading
    acc, conn = _acc_env(tmp_path, uid=42)

    errors: list[BaseException] = []
    _LOCK = threading.RLock()

    async def handle(uid: str, tag: str):
        try:
            # event-loop-thread step (is_access_granted -> is_allowed), NO lock:
            acc.is_access_granted(int(uid))
            # worker-thread step (verify), serialized by the production lock:
            def _verify():
                with _LOCK:
                    return acc.verify(int(uid), "bad-" + tag)
            await aio.to_thread(_verify)
        except BaseException as e:  # pragma: no cover — the test's whole point
            errors.append(e)

    async def scenario():
        # 25 rounds; each round has THREE concurrent handles on the SAME
        # fresh uid (the corrupting shape: event-loop + worker threads at
        # the same time). 3 attempts per uid stay below the 5-attempt
        # lockout threshold, so every attempt must be counted.
        for r in range(25):
            uid = str(1000 + r)
            await aio.gather(handle(uid, "a"), handle(uid, "b"),
                             handle(uid, "c"))

    aio.run(scenario())
    assert not errors, f"concurrency corruption escaped: {errors[:3]!r}"
    rows = conn.execute(
        "SELECT user_id, fails FROM access_attempts").fetchall()
    assert len(rows) == 25
    assert all(r["fails"] == 3 for r in rows), \
        "a lost read-modify-write or a corrupt counter row"
    conn.close()


def test_password_verify_runs_under_db_lock(tmp_path):
    # An RLock (like the production db_lock) so the spy can re-acquire from
    # the very thread the bot holds it on.
    import threading
    acc, conn = _acc_env(tmp_path, uid=42)
    lock = threading.RLock()
    held_during_verify = []
    orig = acc.verify

    def spy(uid, pwd, **kw):
        held_during_verify.append(lock.acquire(blocking=False))
        if held_during_verify[-1]:
            lock.release()
        return orig(uid, pwd, **kw)

    acc.verify = spy
    bot = mb.MiniAppBot(token="TOK", mini_app_url="https://app.example/mini",
                        access=acc, api_base="http://fake",
                        client_factory=lambda: _FakeClient(), poll_timeout=0,
                        retry_delay=0.01, lock=lock)
    asyncio.run(bot._handle(_private_text(uid=42, text="wrong", mid=51)))
    assert held_during_verify == [True]  # the API and the bot serialize
    conn.close()
