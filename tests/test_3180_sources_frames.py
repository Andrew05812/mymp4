"""3.18.0 — honest private-source links + frame gallery (select/delete).

Owner filings:
- «приватные источники не открываются во вкладке Источники» (8-я жалоба):
  каналы, чьи владельцы ЗАПРЕТИЛИ экспорт приглашений (ChatAdminRequired),
  не могут дать t.me/+hash — мёртвая t.me/c/ ссылка честнее помечается
  как закрытая, а не открывается в никуда.
- «просмотр/выбор всех уже сгенерированных кадров и удаление».
"""
import json
import os
import sqlite3

os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
os.environ.setdefault("BOT_TOKEN", "TEST:BOT")
os.environ.setdefault("OWNER_ID", "1")
os.environ.setdefault("TARGET_CHAT", "-1000000000001")

import pytest
from fastapi.testclient import TestClient

from tests.test_3157_latency_publish import (
    BOT,
    OWNER,
    H,
    FakeTelegram,
    JPEG,
    _Media,
)

PRIV_ID = -1001234567890


@pytest.fixture
def env(tmp_path):
    from app.api import build_app
    from app.core import auth as authmod
    from app.core import db as dbmod
    from app.core import events as evmod
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue
    from app.core.sources import Source, SourceKind

    class _Cache:
        def is_stale(self):
            return False

        def get(self):
            return [Source(id=PRIV_ID, title="Закрытый канал",
                           kind=SourceKind.CHANNEL, username=None)]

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
                    frame_dir=frames_dir, auth_required=False,
                    source_cache=_Cache())
    yield {"conn": conn, "db": db, "posts": posts, "queue": queue,
           "tg": tg, "app": app, "frames_dir": frames_dir}
    conn.close()


def _seed_video(posts, msg_id=88301):
    class M:
        video = _Media(msg_id)
        photo = None
        gif = False
        video_note = None
        document = None
        animation = None
        text = "оригинал"
    return posts.capture_single(source_id=100, origin_chat=-1000,
                                origin_msg_id=msg_id, message=M())


def _make_pool(frames_dir, post_id):
    """Two real pool files + sidecar, like frames.extract_pool produces."""
    from app.core import frames
    moments = []
    for k in (0, 1):
        fp = frames_dir / f"frame-{post_id}-p{k}.jpg"
        fp.write_bytes(JPEG)
        moments.append({"path": str(fp), "at_seconds": 1.0 + k})
    frames.pool_path(frames_dir, post_id).write_text(
        json.dumps({"moments": moments}, ensure_ascii=False),
        encoding="utf-8")
    return moments


# ------------------------------------------------- private source honesty
def test_blocked_private_source_is_marked_honestly(env):
    """A recorded permanent export failure => open_link=None + a reason,
    NOT a dead t.me/c/ link the owner's client silently ignores."""
    db = env["db"]
    db.set_setting(f"invite_fail:{PRIV_ID}", "export_denied")
    with TestClient(env["app"]) as c:
        st = c.get("/api/state", headers=H()).json()
        row = next(s for s in st["sources"] if s["id"] == PRIV_ID)
        assert row.get("open_link") is None
        assert row.get("open_link_kind") == "blocked"
        assert "запретил" in row.get("open_block_reason", "")


def test_retry_invite_clears_the_fail_record(env):
    db = env["db"]
    db.set_setting(f"invite_fail:{PRIV_ID}", "export_denied")
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/sources/{PRIV_ID}/retry-invite", headers=H(),
                   json={})
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "started": True}
        assert db.get_setting(f"invite_fail:{PRIV_ID}") is None


def test_unresolved_private_source_still_offers_member_link(env):
    """No cached invite AND no failure record: the legacy member-only
    t.me/c/ link stays (it works for members) — unchanged behaviour."""
    with TestClient(env["app"]) as c:
        st = c.get("/api/state", headers=H()).json()
        row = next(s for s in st["sources"] if s["id"] == PRIV_ID)
        assert row.get("open_link") == "https://t.me/c/1234567890"
        assert row.get("open_link_kind") is None


# ------------------------------------------------------- frame gallery
def test_frame_gallery_list_select_delete(env):
    from app.core import frames
    posts, db = env["posts"], env["db"]
    p = _seed_video(posts, msg_id=88301)
    frames_dir = env["frames_dir"]
    moments = _make_pool(frames_dir, p.id)
    # current frame = pool slot 0
    db.conn.execute("UPDATE posts SET frame_path=? WHERE id=?",
                    (str(moments[0]["path"]), p.id))
    db.conn.commit()
    with TestClient(env["app"]) as c:
        d = c.get(f"/api/posts/{p.id}/frames", headers=H()).json()
        assert d["count"] == 2
        names = [f["name"] for f in d["frames"]]
        assert names == [f"frame-{p.id}-p0.jpg", f"frame-{p.id}-p1.jpg"]
        assert d["frames"][0]["current"] is True
        assert d["frames"][1]["current"] is False
        # select p1 -> it becomes the current frame
        r = c.post(f"/api/posts/{p.id}/frames/select", headers=H(),
                   json={"name": f"frame-{p.id}-p1.jpg"})
        assert r.status_code == 200, r.text
        assert posts.get(p.id).frame_path.endswith("p1.jpg")
        d2 = c.get(f"/api/posts/{p.id}/frames", headers=H()).json()
        assert d2["frames"][1]["current"] is True
        # delete the NON-current p0 -> file gone + sidecar in sync
        r = c.delete(f"/api/posts/{p.id}/frames/frame-{p.id}-p0.jpg",
                     headers=H())
        assert r.status_code == 200, r.text
        assert not (frames_dir / f"frame-{p.id}-p0.jpg").exists()
        side = json.loads(frames.pool_path(frames_dir, p.id).read_text(
            encoding="utf-8"))
        assert len(side["moments"]) == 1
        # delete the CURRENT p1 -> honest 409
        r = c.delete(f"/api/posts/{p.id}/frames/frame-{p.id}-p1.jpg",
                     headers=H())
        assert r.status_code == 409


def test_frame_gallery_rejects_foreign_names(env):
    posts = env["posts"]
    p = _seed_video(posts, msg_id=88302)
    frames_dir = env["frames_dir"]
    _make_pool(frames_dir, p.id)
    with TestClient(env["app"]) as c:
        # traversal / other post / the auto frame itself: all 400
        for bad in ("..%2F..%2Fetc", f"frame-{p.id + 1}-p0.jpg",
                    f"frame-{p.id}.jpg"):
            r = c.post(f"/api/posts/{p.id}/frames/select", headers=H(),
                       json={"name": bad})
            assert r.status_code == 400, (bad, r.status_code)
            r = c.delete(f"/api/posts/{p.id}/frames/{bad}", headers=H())
            assert r.status_code in (400, 404), (bad, r.status_code)

# ------------------------------------------------- 3.19.0 visibility fixes
def test_gallery_includes_current_frame_without_pool(env):
    """Owner: «не вижу галерею» — a post captured before the pool existed
    still has frame-<id>.jpg; the gallery must show it, not be empty."""
    posts = env["posts"]
    p = _seed_video(posts, msg_id=88303)
    frames_dir = env["frames_dir"]
    auto = frames_dir / f"frame-{p.id}.jpg"
    auto.write_bytes(JPEG)
    env["db"].conn.execute("UPDATE posts SET frame_path=? WHERE id=?",
                           (str(auto), p.id))
    env["db"].conn.commit()
    with TestClient(env["app"]) as c:
        d = c.get(f"/api/posts/{p.id}/frames", headers=H()).json()
        assert d["count"] == 1
        assert d["frames"][0]["name"] == f"frame-{p.id}.jpg"
        assert d["frames"][0]["current"] is True
        # delete must NOT remove the auto (current) frame — pool slots only
        r = c.delete(f"/api/posts/{p.id}/frames/frame-{p.id}.jpg", headers=H())
        assert r.status_code == 400
        assert auto.exists()


def test_detail_carries_generated_description(env):
    """Owner: «не вижу сгенерированных описаний» — the description travels
    with the detail payload so the preview can SHOW it."""
    posts = env["posts"]
    p = _seed_video(posts, msg_id=88304)
    env["db"].set_setting(f"desc:{p.id}", "Девушка готовит ужин")
    with TestClient(env["app"]) as c:
        d = c.get(f"/api/posts/{p.id}", headers=H()).json()
        assert d.get("description") == "Девушка готовит ужин"
