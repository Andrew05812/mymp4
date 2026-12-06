"""Tests for the real multi-account runtime (3.7.1) — via an ISOLATED transport.

A fake Telethon-like client factory is injected, so NO real Telegram I/O happens.
These tests prove the account ARCHITECTURE and lifecycle (connect/authorize/
pause/resume/disconnect, per-account error isolation, QR-login state machine,
honest connected-state, per-account handler routing). They do NOT prove a real
Telegram login — that boundary is documented separately (see KNOWN-LIMITATIONS).
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from app.core import account_manager as am
from app.core.accounts import AccountStore
from app.core.db import Database


class FakeLogin:
    def __init__(self, url, complete_now=False):
        self.url = url
        self._complete = complete_now
        self._done = asyncio.Event()
        if complete_now:
            self._done.set()

    def authorize(self):
        self._done.set()

    async def wait(self, timeout=None):
        try:
            await asyncio.wait_for(self._done.wait(), timeout or 0.2)
        except TimeoutError:
            raise  # propagate as "still pending"
        return True


class FakeClient:
    """Stands in for a Telethon client. Configurable authorization outcome."""

    def __init__(self, *, authorized=True, fail_connect=False):
        self._authorized = authorized
        self._fail_connect = fail_connect
        self.connected = False
        self.handlers = []
        self.session_name = None
        self._login = None

    # connection
    async def connect(self):
        if self._fail_connect:
            raise RuntimeError("boom: connection refused")
        self.connected = True

    async def is_connected(self):
        return self.connected

    async def is_user_authorized(self):
        return self._authorized

    async def disconnect(self):
        self.connected = False

    # events
    def add_event_handler(self, handler, filter):
        self.handlers.append((handler, filter))

    # login
    async def qr_login(self):
        self._login = FakeLogin("https://qr.example/xyz")
        return self._login

    async def get_me(self):
        class Me:
            id = 999001
            username = "second_account"
        return Me()


def make_factory(outcomes):
    """outcomes: dict account_id -> dict(authorized, fail_connect). The manager
    calls the factory with a session_name like 'account_<id>'."""
    created = []

    def factory(session_name: str):
        aid = int(session_name.split("_")[1]) if session_name.startswith("account_") else 1
        cfg = outcomes.get(aid, {"authorized": True, "fail_connect": False})
        c = FakeClient(authorized=cfg.get("authorized", True),
                       fail_connect=cfg.get("fail_connect", False))
        c.session_name = session_name
        created.append(c)
        return c
    return factory, created


@pytest.fixture
def store(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "am.db"))
    Database(conn)
    a = AccountStore(conn)
    yield a, conn
    conn.close()


def test_connect_authorized_is_connected(store):
    a, _ = store
    aid = a.add(username="@second")
    factory, created = make_factory({aid: {"authorized": True}})
    mgr = am.AccountManager(a, factory, on_event=lambda aid, m: None)

    async def go():
        await mgr.connect(aid)
    asyncio.run(go())
    st = mgr._status_one(aid)
    assert st["connected"] is True
    assert st["runtime_status"] == "connected"
    # a real client instance was created and wired
    assert len(created) == 1 and created[0].connected
    # the account's live client is retrievable (for the forward processor)
    assert mgr.client_for(aid) is created[0]


def test_connect_unauthenticated(store):
    a, _ = store
    aid = a.add(username="@second")
    factory, _ = make_factory({aid: {"authorized": False}})
    mgr = am.AccountManager(a, factory, on_event=lambda aid, m: None)

    async def go():
        await mgr.connect(aid)
    asyncio.run(go())
    st = mgr._status_one(aid)
    # NOT connected — a DB row being 'active' is not treated as connected.
    assert st["connected"] is False
    assert st["runtime_status"] == "unauthenticated"
    with pytest.raises(RuntimeError):
        mgr.client_for(aid)


def test_error_isolation(store):
    """A failing account must not affect other accounts."""
    a, _ = store
    good = a.add(username="@good")
    bad = a.add(username="@bad")
    factory, _ = make_factory({good: {"authorized": True},
                               bad: {"fail_connect": True}})
    mgr = am.AccountManager(a, factory, on_event=lambda aid, m: None)

    async def go():
        await mgr.connect(bad)   # raises internally, isolated
        await mgr.connect(good)  # still works
    asyncio.run(go())
    assert mgr._status_one(bad)["runtime_status"] == "error"
    assert mgr._status_one(bad)["last_error"]
    assert mgr._status_one(good)["connected"] is True


def test_pause_and_resume(store):
    a, _ = store
    aid = a.add(username="@second")
    factory, _ = make_factory({aid: {"authorized": True}})
    mgr = am.AccountManager(a, factory, on_event=lambda aid, m: None)

    async def go():
        await mgr.connect(aid)
        await mgr.pause(aid)
        s1 = mgr._status_one(aid)
        await mgr.resume(aid)
        s2 = mgr._status_one(aid)
        return s1, s2
    s1, s2 = asyncio.run(go())
    assert s1["paused"] is True and s1["runtime_status"] == "paused"
    assert s2["paused"] is False and s2["runtime_status"] == "connected"


def test_qr_login_flow(store):
    """login_start returns a QR; a later poll after the user scans -> authorized."""
    a, _ = store
    aid = a.add(username="@second")
    factory, created = make_factory({aid: {"authorized": False}})
    mgr = am.AccountManager(a, factory, on_event=lambda aid, m: None)

    async def go():
        r = await mgr.login_start(aid)
        assert r["ok"] and r["status"] == "pending"
        assert r["qr_png"]  # a base64 PNG QR for the Mini App
        # the user "scans" -> authorize the pending login, and mark the client
        # authorized so get_me works.
        client = mgr._runtime(aid).client
        client._authorized = True
        client._login._done.set()
        p = await mgr.login_poll(aid)
        return r, p
    r, p = asyncio.run(go())
    assert p["status"] == "authorized"
    st = mgr._status_one(aid)
    assert st["connected"] is True
    # the real Telegram user id was stored on the account row
    assert a.get(aid)["user_id"] == 999001


def test_primary_client_registration(store):
    """The app's main client is registered as the primary (id=1) runtime, so
    the primary account is 'connected' without a second connection."""
    a, _ = store
    main = object()
    mgr = am.AccountManager(a, lambda s: None, on_event=lambda aid, m: None)
    mgr.set_primary_client(main)
    st = mgr._status_one(1)
    assert st["connected"] is True
    assert mgr.client_for(1) is main
    assert mgr.client_for(None) is main


def test_status_all_primary_first(store):
    a, _ = store
    a2 = a.add(username="@b")
    a3 = a.add(username="@c")
    factory, _ = make_factory({})
    mgr = am.AccountManager(a, factory, on_event=lambda aid, m: None)
    order = [d["id"] for d in mgr.status_all()]
    assert order[0] == 1  # primary first
    assert set(order) == {1, a2, a3}


def test_handler_routing_and_pause_gate(store):
    """A registered handler only fires for the owning account's sources and
    is silenced while paused."""
    a, _ = store
    aid = a.add(username="@second")
    a.set_source_account(2001, aid)  # source 2001 belongs to this account
    factory, created = make_factory({aid: {"authorized": True}})
    received = []

    async def on_event(acc_id, msg):
        received.append((acc_id, msg.id))

    mgr = am.AccountManager(a, factory, on_event=on_event,
                            source_account_of=lambda cid: aid if cid == 2001 else None)

    async def go():
        await mgr.connect(aid)
        client = created[-1]
        assert client.handlers, "no handler registered"
        handler = client.handlers[0][0]

        class Ev:
            def __init__(s, cid, mid):
                s.chat_id = cid
                s.outgoing = False
                s.is_private = False
                class M:
                    def __init__(self, i):
                        self.id = i
                s.message = M(mid)
        # owned source -> handled
        await handler(Ev(2001, 77))
        assert received == [(aid, 77)]
        # foreign source -> filtered by the per-account filter (not the handler)
        filt = client.handlers[0][1]
        assert await filt(Ev(2001, 1)) is True
        assert await filt(Ev(3003, 2)) is False
        # pause silences the handler
        await mgr.pause(aid)
        await handler(Ev(2001, 88))
        assert received == [(aid, 77)]  # 88 dropped while paused
    asyncio.run(go())
