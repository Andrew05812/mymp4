"""3.26.2 — repair endpoint for the 3.26.0 forward window (dest_msg=None:
delivered copies kept the original caption instead of the template)."""
from __future__ import annotations

import datetime
import sqlite3

import pytest
from fastapi.testclient import TestClient

from tests.test_3157_latency_publish import BOT, OWNER, H, FakeTelegram, _seed_video


@pytest.fixture
def env(tmp_path):
    """Same self-contained construction as test_3170's env (CI-proven)."""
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
    tg = FakeTelegram()
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False)
    yield {"conn": conn, "db": db, "posts": posts, "queue": queue,
           "tg": tg, "app": app, "frames_dir": frames_dir}
    conn.close()


def _broken_task(database, p, completed_at=1798662126):
    database.conn.execute(
        "INSERT INTO queue (source_id, tg_msg_id, status, detected_at, "
        "enqueued_at, started_at, completed_at, idempotency) "
        "VALUES (?, ?, 'succeeded', 1, 1, 1, ?, ?)",
        (p.source_id, p.origin_msg_id, completed_at,
         f"repair-test-{p.origin_msg_id}"))
    database.conn.commit()


def test_repair_captions_matches_by_date_and_edits(env, monkeypatch):
    posts, database, tg = env["posts"], env["db"], env["tg"]
    p = _seed_video(posts, msg_id=77501)
    _broken_task(database, p)

    # the delivered copy in the destination: a user-account forward stamps
    # it with the FORWARD time = the task's completed_at (3.26.3 finding)
    class DestMsg:
        id = 4242
        date = datetime.datetime.fromtimestamp(1798662126,
                                               datetime.timezone.utc)

    async def _gm(chat, ids=None, limit=None):
        return [DestMsg()]

    monkeypatch.setattr(tg, "get_messages", _gm)

    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/repair-captions", headers=H(),
                   json={"since_ts": 0, "limit": 100})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["checked"] == 1
        assert d["repaired"] == 1, d
        assert d["items"][0]["dest_msg"] == 4242
    # caption edit went through the fake client, delivered id recorded
    assert tg.edits and tg.edits[-1][1] == 4242
    row = database.conn.execute(
        "SELECT delivered_msg_id FROM queue "
        "WHERE source_id=? AND tg_msg_id=?",
        (p.source_id, p.origin_msg_id)).fetchone()
    assert row["delivered_msg_id"] == 4242


def test_repair_captions_no_match_is_honest(env, monkeypatch):
    posts, database, tg = env["posts"], env["db"], env["tg"]
    p = _seed_video(posts, msg_id=77502)
    _broken_task(database, p)

    class OldMsg:
        id = 5555
        date = datetime.datetime.fromtimestamp(1_000_000,
                                               datetime.timezone.utc)

    async def _gm(chat, ids=None, limit=None):
        return [OldMsg()]

    monkeypatch.setattr(tg, "get_messages", _gm)
    with TestClient(env["app"]) as c:
        r = c.post("/api/queue/repair-captions", headers=H(),
                   json={"since_ts": 0, "limit": 100})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["checked"] == 1
        assert d["repaired"] == 0
        assert "no delivered copy matched" in d["items"][0]["why"]
    row = database.conn.execute(
        "SELECT delivered_msg_id FROM queue "
        "WHERE source_id=? AND tg_msg_id=?",
        (p.source_id, p.origin_msg_id)).fetchone()
    assert row["delivered_msg_id"] is None