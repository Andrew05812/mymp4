"""3.16.4: in-place media edit on re-publish + invite links + frame
visibility from the card list.

Owner batch: (1) «в тг есть возможность менять медиа без удаления
сообщения — проверь» — VERIFIED on prod (Saved Messages probe:
messages.editMessage with a new file keeps the SAME id), so the
re-publish now EDITS the album's image message instead of
delete+re-send; (2) private sources must OPEN for a non-member owner —
exported invite links (t.me/+hash) served from the settings cache;
(3) the card list must FILL IN frames: /thumb now schedules the frame
generation for frameless videos.
"""
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from tests.test_3157_latency_publish import BOT, JPEG, OWNER, H, _FrameRes, _publish, _seed_video


class _Msg:
    def __init__(self, mid, photo=False, fake=None):
        self.id = mid
        self.media = object()
        self.photo = object() if photo else None
        self._fake = fake

    async def edit(self, file=None, text=None, parse_mode=None):
        # STRICT: mirrors telethon's real Message.edit -> edit_message()
        # signature, which has text= and NO caption= (prod TypeError
        # 28.12: "edit_message() got an unexpected keyword argument
        # 'caption'" silently forced delete+re-send). A lenient fake
        # here masked the bug — never loosen this.
        if self._fake is not None:
            self._fake.media_edits.append(
                {"id": self.id, "file": file, "text": text,
                 "parse_mode": parse_mode})
        return self


class FakeTelegram2:
    """Extended fake: album messages can be IMAGE messages that record
    in-place media edits."""

    def __init__(self):
        self.edits = []
        self.sent = []
        self.deleted = []
        self.media_edits = []
        self.photo_ids = set()
        self._next_id = 9000

    async def is_connected(self):
        return True

    async def edit_message(self, entity, msg_id, *, text, parse_mode=None):
        self.edits.append((entity, msg_id, text, parse_mode))
        return object()

    async def get_messages(self, chat, ids=None, limit=None):
        if isinstance(ids, (list, tuple)):
            return [_Msg(i, photo=(i in self.photo_ids), fake=self)
                    for i in ids]
        if ids is None:
            return None
        return _Msg(ids, photo=(ids in self.photo_ids), fake=self)

    async def send_file(self, chat, media, *, caption=None, parse_mode=None,
                        reply_to=None):
        self._next_id += 1
        self.sent.append({"chat": chat, "caption": caption,
                          "parse_mode": parse_mode, "id": self._next_id})

        class _S:
            id = self._next_id
        return [_S()]

    async def delete_messages(self, chat, ids):
        self.deleted.append((chat, list(ids) if isinstance(ids, (list, tuple))
                             else [ids]))
        return 1


def _make_env2(tmp_path):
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
    tg = FakeTelegram2()
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False)
    return {"conn": conn, "db": db, "posts": posts, "queue": queue,
            "tg": tg, "app": app, "frames_dir": frames_dir}


def _wait_done(c, post_id):
    st = {"state": "idle"}
    for _ in range(400):
        st = c.get(f"/api/posts/{post_id}/frame-status",
                   headers=H()).json()
        if st.get("state") in ("done", "error"):
            break
        time.sleep(0.05)
    return st


def _regen(monkeypatch):
    def fake_gen(_origin_msg_id, post_id, out_dir):
        out = Path(out_dir) / f"frame-{post_id}.jpg"
        out.write_bytes(JPEG)
        return _FrameRes(out, 3.5)
    import app.api.ops as ops_mod
    monkeypatch.setattr(ops_mod, "_frame_gen_for_test", fake_gen,
                        raising=False)


def test_republish_edits_in_place(tmp_path, monkeypatch):
    """Telegram DOES allow replacing a message's media in place (prod-
    verified). The album's image message must be edited: no send, no
    delete, the message ids stay stable."""
    env = _make_env2(tmp_path)
    try:
        p = _seed_video(env["posts"], msg_id=9101)
        _publish(env["queue"], p, delivered=555)
        # publish carries the album; 555 is its IMAGE message
        env["tg"].photo_ids = {555}
        _regen(monkeypatch)
        with TestClient(env["app"]) as c:
            r = c.put(f"/api/posts/{p.id}/caption", headers=H(),
                      json={"caption": "текст", "mode": "replace",
                            "template": None})
            assert r.status_code == 200, r.text
            r = c.post(f"/api/posts/{p.id}/regenerate-frame",
                       headers=H(), json={})
            assert r.status_code == 200
            st = _wait_done(c, p.id)
            assert st["state"] == "done", st
            assert st.get("published_updated") is True, st
        assert len(env["tg"].media_edits) == 1
        me = env["tg"].media_edits[0]
        assert me["id"] == 555
        assert me["file"].endswith(f"frame-{p.id}.jpg")
        assert "текст" in (me["text"] or "")
        # NO new message, NO deletion — the id and the channel link stay
        assert env["tg"].sent == []
        assert env["tg"].deleted == []
        pub = env["queue"].publication_for(p.source_id, p.origin_msg_id)
        assert pub["delivered_msg_id"] == 555
    finally:
        env["conn"].close()


def test_republish_falls_back_when_edit_refused(tmp_path, monkeypatch):
    """No image message in the delivered album -> the honest fallback
    (send new, delete old, repoint) still works."""
    env = _make_env2(tmp_path)
    try:
        p = _seed_video(env["posts"], msg_id=9102)
        _publish(env["queue"], p, delivered=555)
        env["tg"].photo_ids = set()  # nothing editable
        _regen(monkeypatch)
        with TestClient(env["app"]) as c:
            r = c.post(f"/api/posts/{p.id}/regenerate-frame",
                       headers=H(), json={})
            assert r.status_code == 200
            st = _wait_done(c, p.id)
            assert st["state"] == "done", st
        assert env["tg"].media_edits == []
        assert len(env["tg"].sent) == 1
        assert env["tg"].deleted and env["tg"].deleted[0][1] == [555]
    finally:
        env["conn"].close()


def test_thumb_404_for_frameless_video_does_not_500(tmp_path):
    """The card list must never hard-fail on a frameless video — and the
    404 path must survive the new schedule-generation hook."""
    env = _make_env2(tmp_path)
    try:
        p = _seed_video(env["posts"], msg_id=9103)
        with TestClient(env["app"]) as c:
            r = c.get(f"/api/posts/{p.id}/thumb", params={"pos": 1},
                      headers=H())
            assert r.status_code == 404, r.text
    finally:
        env["conn"].close()


# ------------------------------------------------------- invite links (state)
def _init_data_h() -> dict:
    data = {"user": json.dumps({"id": OWNER, "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = __import__("hmac").new(
        b"WebAppData", BOT.encode(), __import__("hashlib").sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = __import__("hmac").new(
        secret, check.encode(), __import__("hashlib").sha256).hexdigest()
    return {"X-Init-Data": urlencode(data)}


def test_state_serves_cached_invite_for_private_source(tmp_path):
    """t.me/c/<id> opens ONLY for members; the owner is not one. The
    cached exported invite (t.me/+hash) must win for every user."""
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
            return [Source(id=-1002123508241, title="Щавель приватный",
                           kind=SourceKind.CHANNEL, username=None)]

    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = dbmod.Database(conn)
    db.set_setting("invite:-1002123508241", "https://t.me/+InviteHash123")
    el = evmod.EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)

    class _TG:
        async def is_connected(self):
            return True

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=_TG(), events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False,
                    source_cache=_Cache())
    with TestClient(app) as c:
        d = c.get("/api/state", headers=_init_data_h()).json()
    conn.close()
    it = {x["id"]: x for x in d["sources"]}[-1002123508241]
    assert it["open_link"] == "https://t.me/+InviteHash123"
    assert it.get("open_link_kind") == "invite"