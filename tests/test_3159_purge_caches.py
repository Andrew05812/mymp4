"""3.15.9: the owner can purge the frames/media caches himself.

POST /api/storage/purge (owner-only) wipes the whole frames dir and/or
the whole media cache — dry-run first, audit recorded. Both targets are
pure caches (re-derivable / re-downloadable); user data is never touched.
"""
import sqlite3
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core import storage

BOT = "TEST:BOT"
OWNER = 123


# ------------------------------------------------------------- purge_caches
def test_purge_caches_wipes_only_the_two_cache_dirs(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE post_items (post_id INT, pos INT, media_type TEXT)")
    conn.execute("CREATE TABLE posts (id INT)")

    data = tmp_path / "data"
    (data / "frames").mkdir(parents=True)
    (data / "media-cache").mkdir(parents=True)
    (data / "frames" / "frame-1.jpg").write_bytes(b"12345")
    (data / "media-cache" / "abc.mp4").write_bytes(b"67890")
    (data / "session.session").write_bytes(b"do-not-touch")

    # dry run changes nothing
    r = storage.purge_caches(conn, data, frames=True, dry_run=True)
    assert r["removed_count"] == 1 and r["dry_run"] is True
    assert (data / "frames" / "frame-1.jpg").exists()

    r = storage.purge_caches(conn, data, frames=True, media_cache=True)
    assert r["removed_count"] == 2
    assert r["freed_bytes"]["frames"] == 5
    assert not (data / "frames" / "frame-1.jpg").exists()
    assert not (data / "media-cache" / "abc.mp4").exists()
    # the session and the dirs themselves survive
    assert (data / "session.session").read_bytes() == b"do-not-touch"
    assert (data / "frames").is_dir()


# --------------------------------------------------------- API-level tests
def _init_data(uid: int | None = None) -> str:
    import hashlib
    import hmac
    import json

    data = {"user": json.dumps({"id": OWNER if uid is None else uid,
                                "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H(uid: int | None = None) -> dict:
    return {"X-Init-Data": _init_data(uid)}


def _env(tmp_path):
    from app.api import build_app
    from app.core import auth as authmod
    from app.core.db import Database
    from app.core.events import EventLog
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue

    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=None, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False)
    return {"conn": conn, "db": db, "app": app, "tmp": tmp_path,
            "frames_dir": frames_dir}


@pytest.fixture
def env(tmp_path):
    e = _env(tmp_path)
    yield e
    e["conn"].close()


def test_storage_purge_owner_only_and_works(env):
    tmp = env["tmp"]
    (tmp / "frames" / "frame-9.jpg").write_bytes(b"x" * 10)
    (tmp / "media-cache").mkdir(exist_ok=True)
    (tmp / "media-cache" / "v.mp4").write_bytes(b"y" * 20)
    with TestClient(env["app"]) as c:
        # non-owner is refused
        r = c.post("/api/storage/purge", headers=H(uid=999),
                   json={"frames": True})
        assert r.status_code == 403
        # neither target selected -> 400
        r = c.post("/api/storage/purge", headers=H(), json={})
        assert r.status_code == 400
        # dry run leaves files
        r = c.post("/api/storage/purge", headers=H(),
                   json={"frames": True, "media_cache": True,
                         "dry_run": True})
        assert r.status_code == 200
        assert r.json()["removed_count"] == 2
        assert (tmp / "frames" / "frame-9.jpg").exists()
        # real purge
        r = c.post("/api/storage/purge", headers=H(),
                   json={"frames": True, "media_cache": True})
        assert r.status_code == 200
        body = r.json()
        assert body["removed_count"] == 2
        assert body["freed_total"] == 30
        assert not (tmp / "frames" / "frame-9.jpg").exists()
        assert not (tmp / "media-cache" / "v.mp4").exists()
        # audited
        aud = c.get("/api/audit", headers=H()).json()["items"]
        assert any(a.get("action") == "storage.purge" for a in aud)
