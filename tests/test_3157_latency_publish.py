"""3.15.7 owner batch — preview latency, one-call preview, rendered captions.

Owner reports addressed here:
* «много моментов всё ещё грузится очень долго» — opening a post preview used
  to make THREE sequential Worker→Funnel round-trips (detail, route-preview,
  forward history) plus a frame-status probe. `GET /api/posts/{id}` now
  accepts `include=route,forwarded` and carries the SAME server answers plus
  the in-memory frame state in ONE response; the standalone endpoints stay
  unchanged for compatibility. The plain detail payload stays lean.
* «изменение поста в мини-аппе — в том числе при пересоздании нового кадра» —
  the published message (caption edit AND the re-publish after «Новый кадр»)
  used the raw `post.caption`, ignoring the operator's mode/template. Both
  now use `_delivered_caption_text` — the SAME renderer as the preview/send.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.core import auth as authmod
from app.core.db import Database
from app.core.events import EventLog
from app.core.password_auth import Access
from app.core.posts import PostStore
from app.core.queue import Queue

BOT = "TEST:BOT"
OWNER = 123
JPEG = b"\xff\xd8\xff\xe0" + b"JPEGDATA" * 8 + b"\xff\xd9"


def _init_data(uid: int | None = None) -> str:
    data = {"user": json.dumps({"id": OWNER if uid is None else uid,
                                "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H() -> dict:
    return {"X-Init-Data": _init_data()}


class FakeTelegram:
    """Minimal Telethon surface for propagation/re-publish assertions."""

    def __init__(self):
        self.edits = []
        self.sent = []
        self.deleted = []
        self._next_id = 9000

    class _Msg:
        def __init__(self, mid):
            self.id = mid
            self.media = object()

    class _Sent:
        def __init__(self, mid):
            self.id = mid

    async def is_connected(self):
        return True

    async def edit_message(self, entity, msg_id, *, text, parse_mode=None):
        self.edits.append((entity, msg_id, text, parse_mode))
        return object()

    async def get_messages(self, chat, ids=None, limit=None):
        # Real Telethon contract: ids=<int> -> a SINGLE Message, list -> list.
        # (The 3.15.5 re-publish did msgs[0] on the single object and failed
        # on EVERY production run; this fake pins the fix.)
        if isinstance(ids, (list, tuple)):
            return [self._Msg(i) for i in ids]
        return self._Msg(ids) if ids is not None else None

    async def send_file(self, chat, media, *, caption=None, parse_mode=None,
                        reply_to=None):
        self._next_id += 1
        self.sent.append({"chat": chat, "caption": caption,
                          "parse_mode": parse_mode, "id": self._next_id})
        return [self._Sent(self._next_id)]

    async def delete_messages(self, chat, ids):
        self.deleted.append((chat, list(ids) if isinstance(ids, (list, tuple))
                             else [ids]))
        return 1


def _make_env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)
    tg = FakeTelegram()
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    from app.api import build_app
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False)
    return {"conn": conn, "db": db, "posts": posts, "queue": queue,
            "tg": tg, "app": app, "frames_dir": frames_dir}


@pytest.fixture
def env(tmp_path):
    e = _make_env(tmp_path)
    yield e
    e["conn"].close()


class _Media:
    def __init__(self, mid):
        self.id = f"fid-{mid}"
        self.size = 1024


def _seed_video(posts, *, msg_id=7101, source_id=100, chat=-1000):
    class M:
        video = _Media(msg_id)
        photo = None
        gif = False
        video_note = None
        document = None
        animation = None
        text = "оригинал"
    return posts.capture_single(source_id=source_id, origin_chat=chat,
                                origin_msg_id=msg_id, message=M())


def _publish(queue, post, *, delivered=555, destination=-1004202424528):
    queue.enqueue(post.source_id, post.origin_msg_id, media_type="video")
    t = queue.claim(limit=1)[0]
    queue.complete(t["id"], destination=destination,
                   delivered_msg_id=delivered)
    return t


# ------------------------------------------- one-call preview (include=...)
def test_detail_include_bundles_route_forwarded_and_frame_state(env):
    p = _seed_video(env["posts"])
    with TestClient(env["app"]) as c:
        bare = c.get(f"/api/posts/{p.id}", headers=H())
        assert bare.status_code == 200
        bd = bare.json()
        assert "route_plan" not in bd and "forwarded" not in bd
        assert bd["frame_state"]["state"] == "idle"

        full = c.get(f"/api/posts/{p.id}?include=route,forwarded", headers=H())
        assert full.status_code == 200
        fd = full.json()
        # the folded route plan is the SAME payload the standalone endpoint
        # returns; the forward history is the SAME ledger as /forwarded.
        solo = c.post("/api/topics/route-preview", headers=H(),
                      json={"post_id": p.id}).json()
        assert fd["route_plan"] == solo
        fwd_solo = c.get(f"/api/posts/{p.id}/forwarded", headers=H()).json()
        assert fd["forwarded"] == fwd_solo
        assert fd["rendered_caption"]["text"]  # detail itself is unchanged


def test_detail_include_unknown_tokens_are_ignored(env):
    p = _seed_video(env["posts"])
    with TestClient(env["app"]) as c:
        d = c.get(f"/api/posts/{p.id}?include=bogus", headers=H()).json()
        assert "route_plan" not in d and "forwarded" not in d


# --------------------------------- caption edit propagates the RENDERED text
def test_caption_propagation_applies_mode_and_template(env):
    """prepend mode + template: the published copy must carry the template
    prefix, not the bare original (the old code sent p.caption raw)."""
    p = _seed_video(env["posts"])
    _publish(env["queue"], p)
    with TestClient(env["app"]) as c:
        r = c.put(f"/api/posts/{p.id}/caption", headers=H(),
                  json={"caption": "оригинал **[ссылка](https://t.me/+abc123)**",
                        "mode": "prepend",
                        "template": "В начало {date}"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["published_updated"] is True
    assert len(env["tg"].edits) == 1
    ent, mid, text, pm = env["tg"].edits[0]
    assert (ent, mid) == (-1004202424528, 555)
    assert text.startswith("В начало ")
    # 3.27.10: the send boundary strips the Mini App data-ext marker —
    # Telegram's HTML parser does not know it and anchors degraded to
    # plain text (owner: «гиперссылки обычными ссылками»). The delivered
    # edit must carry a CLEAN anchor.
    assert '<b><a href="https://t.me/+abc123">ссылка</a></b>' in text
    assert "data-ext" not in text
    assert "**" not in text  # markdown was converted, never delivered raw
    assert pm == "HTML"


def test_caption_propagation_targets_first_album_member(env):
    """Prod audit 26.12: album deliveries (frame photo + video, grouped_id)
    carry the caption ONLY on the FIRST album member — Telegram shows the
    album caption from that item. queue.delivered_msg_id is the LAST sent
    id (the video, caption_len=0), so editing it leaves the visible copy
    unchanged: the owner's «правка не меняет опубликованную копию». The
    propagation must target delivered_msg_ids[0] when a group exists."""
    p = _seed_video(env["posts"])
    t = env["queue"].enqueue(p.source_id, p.origin_msg_id, media_type="video")
    task = env["queue"].claim(limit=1)[0]
    env["queue"].complete(task["id"], destination=-1004202424528,
                          delivered_msg_id=778)
    env["queue"].set_delivered_msg_ids(task["id"], [777, 778])
    del t
    with TestClient(env["app"]) as c:
        r = c.put(f"/api/posts/{p.id}/caption", headers=H(),
                  json={"caption": "обновление", "mode": "replace"})
        assert r.status_code == 200, r.text
        assert r.json()["published_updated"] is True
    assert len(env["tg"].edits) == 1
    ent, mid, text, pm = env["tg"].edits[0]
    # 777 = the FIRST album member (the frame photo carrying the caption),
    # never 778 (the video member whose caption is invisible).
    assert mid == 777
    assert "обновление" in text


def test_caption_edit_replace_with_link_is_html(env):
    p = _seed_video(env["posts"])
    _publish(env["queue"], p)
    with TestClient(env["app"]) as c:
        r = c.put(f"/api/posts/{p.id}/caption", headers=H(),
                  json={"caption": "**жирный** [щавель](https://t.me/+lTnxTiYDH1plODk6)",
                        "mode": "replace", "template": None})
        assert r.status_code == 200, r.text
        assert r.json()["published_updated"] is True
    text = env["tg"].edits[0][2]
    assert "<b>жирный</b>" in text
    assert 'href="https://t.me/+lTnxTiYDH1plODk6"' in text


# ------------------------------- «Новый кадр» re-publish uses the CURRENT text
class _FrameRes:
    def __init__(self, path, at):
        self.path = Path(path)
        self.at_seconds = at


def test_frame_regeneration_republishes_with_rendered_caption(env, monkeypatch):
    p = _seed_video(env["posts"])
    _publish(env["queue"], p, delivered=555)

    def fake_gen(_origin_msg_id, post_id, out_dir):
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(JPEG)
        return _FrameRes(out, 3.5)

    import app.api.ops as ops_mod
    monkeypatch.setattr(ops_mod, "_frame_gen_for_test", fake_gen, raising=False)

    with TestClient(env["app"]) as c:
        # the operator edits the caption, then regenerates the frame
        r = c.put(f"/api/posts/{p.id}/caption", headers=H(),
                  json={"caption": "**новый** [тут](https://t.me/+abc123)",
                        "mode": "replace", "template": None})
        assert r.status_code == 200, r.text
        env["tg"].edits.clear()
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(), json={})
        assert r.status_code == 200 and r.json()["started"] is True
        st = {"state": "idle"}
        for _ in range(400):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
        assert st["published_updated"] is True, st

    assert len(env["tg"].sent) == 1
    sent = env["tg"].sent[0]
    assert "<b>новый</b>" in sent["caption"]
    assert 'href="https://t.me/+abc123"' in sent["caption"]
    assert sent["parse_mode"] == "HTML"
    # the old delivered message was deleted and the queue row repointed
    assert env["tg"].deleted and env["tg"].deleted[0][1] == [555]
    pub = env["queue"].publication_for(p.source_id, p.origin_msg_id)
    assert pub["delivered_msg_id"] == sent["id"]


def test_frame_regeneration_republish_keeps_template(env, monkeypatch):
    """A prepend template must survive the re-publish (the old code sent
    p.caption raw, silently dropping the template on the published copy)."""
    p = _seed_video(env["posts"])
    _publish(env["queue"], p, delivered=777)

    def fake_gen(_origin_msg_id, post_id, out_dir):
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(JPEG)
        return _FrameRes(out, 4.0)

    import app.api.ops as ops_mod
    monkeypatch.setattr(ops_mod, "_frame_gen_for_test", fake_gen, raising=False)

    with TestClient(env["app"]) as c:
        r = c.put(f"/api/posts/{p.id}/caption", headers=H(),
                  json={"caption": "текст", "mode": "append",
                        "template": "хвост {date}"})
        assert r.status_code == 200, r.text
        env["tg"].edits.clear()
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(),
                   json={"at_seconds": 4})
        assert r.status_code == 200
        st = {"state": "idle"}
        for _ in range(400):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st

    cap = env["tg"].sent[0]["caption"]
    assert cap.startswith("текст")
    assert "хвост " in cap


def test_frame_regen_retries_one_transient_download_failure(env, monkeypatch):
    """Owner: «Новый кадр — постоянно какая-то ошибка». A single flaky
    MTProxy download failure must not fail the whole generation: one retry
    (read-only, idempotent) is allowed; SourceGone stays permanent."""
    from app.core import frames as framesmod
    from app.core import media_cache as mc

    p = _seed_video(env["posts"], msg_id=7201)
    cache_dir = Path(env["frames_dir"]).parent / "media-cache"
    cache_dir.mkdir(exist_ok=True)
    calls = {"n": 0}

    async def fake_download(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise mc.DownloadFailed("download produced no file")
        f = cache_dir / "vid.mp4"
        f.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"0" * 64)
        return f

    monkeypatch.setattr(mc, "get_or_download", fake_download)

    def fake_gen(path, *, out_dir, post_id, at_seconds=None,
                 avoid_seconds=None, **kw):
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(JPEG)
        return _FrameRes(out, 2.0)

    monkeypatch.setattr(framesmod, "regenerate_frame", fake_gen)
    from fastapi.testclient import TestClient
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(), json={})
        assert r.status_code == 200
        st = {"state": "idle"}
        for _ in range(600):
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
    assert st["state"] == "done", st
    assert calls["n"] == 2  # one transient failure, one successful retry
