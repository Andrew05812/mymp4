"""3.27.5 — source gap catch-up (owner: «пропущенные за простой посты
вернуть — так не должно быть»)."""
from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core import catchup as cu
from tests.test_3157_latency_publish import BOT, OWNER, H, FakeTelegram


class _FakeClient:
    def __init__(self, pages: dict, boom: set | None = None):
        self.pages = pages      # chat_id -> list[_Msg] newest first
        self.boom = boom or set()

    def iter_messages(self, chat, limit=None, **kw):
        max_id = int(kw.get("max_id") or 0)

        async def _gen():
            if chat in self.boom:
                raise RuntimeError("CHANNEL_PRIVATE")
            page = self.pages.get(chat, [])
            if max_id > 0:
                page = [m for m in page if int(m.id) < max_id]
            for m in page[: (limit or 100)]:
                yield m
        return _gen()


def _m(mid):
    return SimpleNamespace(id=mid)


def test_catchup_source_replays_only_newer_than_watermark():
    client = _FakeClient({-100: [_m(300), _m(290), _m(280)]})
    fed = []

    async def handle(chat, acc, m):
        fed.append(m.id)

    async def run():
        return await cu.catchup_source(client, -100, handle,
                                       known_max_id=285, max_scan=200)
    out = asyncio.run(run())
    assert fed == [300, 290]          # stops AT the watermark, not past it
    assert out["fed"] == 2 and out["scanned"] == 3
    assert out["error"] is None


def test_catchup_source_respects_max_scan():
    client = _FakeClient({-100: [_m(i) for i in range(400, 300, -1)]})

    async def handle(chat, acc, m):
        pass

    async def run():
        return await cu.catchup_source(client, -100, handle,
                                       known_max_id=0, max_scan=50)
    out = asyncio.run(run())
    assert out["scanned"] == 50 and out["fed"] == 50


def test_catchup_source_error_is_data_not_crash():
    client = _FakeClient({}, boom={-100})

    async def handle(chat, acc, m):
        pass

    async def run():
        return await cu.catchup_source(client, -100, handle,
                                       known_max_id=0)
    out = asyncio.run(run())
    assert "CHANNEL_PRIVATE" in out["error"]


def _conn_with_sources(*chats_with_wms):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE sources (channel_id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE posts (source_id INTEGER, origin_msg_id INTEGER)")
    for chat, wm in chats_with_wms:
        conn.execute("INSERT INTO sources VALUES (?)", (chat,))
        if wm:
            conn.execute(
                "INSERT INTO posts VALUES (?, ?), (?, ?)",
                (chat, wm - 5, chat, wm))
    conn.commit()
    return conn


def test_catchup_all_uses_per_source_watermarks_and_paces_unknown():
    """3.27.7: a never-captured source is no longer skipped forever — it
    gets a PACED walk (capped per pass) instead."""
    conn = _conn_with_sources((-100, 300), (-200, 0), (-300, 100))
    client = _FakeClient({-100: [_m(320), _m(310), _m(295)],
                          -300: [_m(150), _m(90)]})
    fed = []

    async def handle(chat, acc, m):
        fed.append((chat, m.id))

    async def run():
        return await cu.catchup_all(client, conn, handle, max_scan=200,
                                    new_source_feed=25)
    rep = asyncio.run(run())
    assert rep["ok"] is True
    t = rep["totals"]
    assert t["sources"] == 3 and t["skipped"] == 0
    assert t["fed"] == 3                             # 320, 310 + 150
    assert (-100, 320) in fed and (-100, 310) in fed
    assert (-300, 150) in fed and (-300, 90) not in fed
    assert (-200, 999) not in fed                    # empty page -> nothing


def test_catchup_all_paces_never_captured_backlog():
    """3.27.7: a huge backlog drains ``new_source_feed`` messages per pass;
    the soft watermark advances down and each pass feeds a disjoint slice."""
    backlog = [_m(i) for i in range(1000, 900, -1)]  # 101 messages
    conn = _conn_with_sources((-200, 0))
    client = _FakeClient({-200: backlog})
    fed = []
    second = []

    async def handle(chat, acc, m):
        fed.append(m.id)

    async def handle2(chat, acc, m):
        second.append(m.id)

    async def run():
        r1 = await cu.catchup_all(client, conn, handle, new_source_feed=25)
        r2 = await cu.catchup_all(client, conn, handle2, new_source_feed=25)
        return r1, r2

    r1, r2 = asyncio.run(run())
    assert r1["sources"][0]["fed"] == 25
    assert fed == list(range(1000, 975, -1))          # newest 25 first
    assert r2["sources"][0]["fed"] == 25
    assert second == list(range(975, 950, -1))        # next slice below
    assert not (set(fed) & set(second))               # disjoint


def test_catchup_all_never_walks_skipped_chats():
    """3.27.7: the destination chat may sit in the sources table — replaying
    it would re-forward our own deliveries."""
    conn = _conn_with_sources((-100, 300), (-420, 0))
    client = _FakeClient({-100: [_m(320)], -420: [_m(900), _m(890)]})
    fed = []

    async def handle(chat, acc, m):
        fed.append((chat, m.id))

    async def run():
        return await cu.catchup_all(client, conn, handle,
                                    skip_chats=(-420,))
    rep = asyncio.run(run())
    assert fed == [(-100, 320)]
    skipped = [s for s in rep["sources"] if s["chat"] == -420]
    assert skipped and skipped[0]["skipped"] == "skip-chat"


# ------------------------------------------------------------ endpoint test

@pytest.fixture
def env(tmp_path):
    from app.api import build_app
    from app.core import auth as authmod
    from app.core import db as dbmod
    from app.core import events as evmod
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = dbmod.Database(conn)
    el = evmod.EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    calls = []

    async def fake_handle(chat, acc, m):
        calls.append((chat, m.id))

    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=FakeTelegram(), events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=tmp_path / "frames", auth_required=False,
                    catchup_handle=fake_handle)
    (tmp_path / "frames").mkdir(exist_ok=True)
    yield {"conn": conn, "app": app, "calls": calls}
    conn.close()


def test_catchup_endpoint_reports_totals(env, monkeypatch):
    async def _fake_all(client, conn, handle, **kw):
        # simulate one replayed message through the injected handle
        await handle(-100, None, _m(500))
        return {"ok": True,
                "totals": {"sources": 1, "scanned": 2, "fed": 1,
                           "errors": 0, "skipped": 0},
                "sources": []}

    monkeypatch.setattr("app.core.catchup.catchup_all", _fake_all)
    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/catchup", headers=H(),
                   json={"max_scan": 100})
        assert r.status_code == 200, r.text
        assert r.json()["totals"]["fed"] == 1
    assert env["calls"] == [(-100, 500)]


# ------------------------------------------------------------ loop tests

class _LoopClient:
    def __init__(self, connected=True):
        self._connected = connected
        self.pages = {-100: [_m(500), _m(400), _m(300)]}

    def is_connected(self):
        return self._connected

    def iter_messages(self, chat, limit=None, **kw):
        max_id = int(kw.get("max_id") or 0)

        async def _gen():
            page = self.pages.get(chat, [])
            if max_id > 0:
                page = [m for m in page if int(m.id) < max_id]
            for m in page[: (limit or 100)]:
                yield m
        return _gen()


def test_catchup_loop_runs_a_pass_and_repeats(monkeypatch):
    """The loop must replay a gap on the FIRST connected pass and keep
    running (owner: auto-check while the service stays up)."""
    conn = _conn_with_sources((-100, 400))  # watermark 400 -> 500 is a gap
    client = _LoopClient()
    fed = []

    async def handle(chat, acc, m):
        fed.append((chat, m.id))

    sleeps = []

    async def _fake_sleep(delay):
        sleeps.append(delay)
        if len(sleeps) >= 3:  # a couple of passes, then stop the loop
            raise asyncio.CancelledError
        return None

    monkeypatch.setattr(cu.asyncio, "sleep", _fake_sleep)

    async def run():
        try:
            await cu.catchup_loop(client, conn, handle, interval=1.0,
                                  connect_timeout=5.0)
        except asyncio.CancelledError:
            pass
    asyncio.run(run())
    assert (-100, 500) in fed
    assert len(sleeps) >= 2  # interval sleeps happened -> loop repeated


def test_catchup_loop_never_feeds_while_disconnected(monkeypatch):
    conn = _conn_with_sources((-100, 400))
    client = _LoopClient(connected=False)
    fed = []

    async def handle(chat, acc, m):
        fed.append((chat, m.id))

    sleeps = []

    async def _fake_sleep(delay):
        sleeps.append(delay)
        if len(sleeps) >= 200:  # bounded: connect_timeout 5s at 5s steps
            raise asyncio.CancelledError
        return None

    monkeypatch.setattr(cu.asyncio, "sleep", _fake_sleep)

    async def run():
        try:
            await cu.catchup_loop(client, conn, handle, interval=1.0,
                                  connect_timeout=5.0)
        except asyncio.CancelledError:
            pass
    asyncio.run(run())
    assert fed == []  # never fed while disconnected


def test_catchup_endpoint_without_handle_is_409(tmp_path):
    from app.api import build_app
    from app.core import auth as authmod
    from app.core import db as dbmod
    from app.core import events as evmod
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = dbmod.Database(conn)
    el = evmod.EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=FakeTelegram(), events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=tmp_path / "frames", auth_required=False)
    (tmp_path / "frames").mkdir(exist_ok=True)
    with TestClient(app) as c:
        r = c.post("/api/queue/catchup", headers=H(), json={})
        assert r.status_code == 409, r.text
    conn.close()