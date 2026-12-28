"""3.17.0 — fully-local ASR description (TinyASR).

Owner: «генерация краткого описания/названия должна происходить полностью
локально», результат — ПЕРВЫЙ блок подписи перед его собственными ссылками
и сеткой. SPEECH-TO-TEXT only (модель слышит речь, не смотрит картинку).

Tests use the `_describe_asr_for_test` seam (same pattern as
`_frame_gen_for_test`): the real TinyASR runtime is proven separately on the
server (reference-audio probe, 28.12) — CI has neither the .so nor the models.
"""
import json
import os
import sqlite3
import time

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
    _seed_video,
)


@pytest.fixture
def env(tmp_path):
    """Self-contained env (same construction as test_3164's _make_env2):
    the cross-module `env` import from test_3157 was NOT collected by the
    CI runner — a local fixture is the reliable pattern (CI 52281356522)."""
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


def _wait_describe(c, post_id, timeout=15.0):
    deadline = time.time() + timeout
    st = {}
    while time.time() < deadline:
        st = c.get(f"/api/posts/{post_id}/describe-status", headers=H()).json()
        if st.get("state") in ("done", "error"):
            return st
        time.sleep(0.2)
    return st


def test_describe_saves_and_prefixes_caption(env, monkeypatch):
    """describe → settings desc:<id> → the caption render puts the
    description FIRST, before the owner's own text."""
    import app.api.ops as ops_mod
    posts, database = env["posts"], env["db"]
    p = _seed_video(posts, msg_id=77101)

    monkeypatch.setitem(ops_mod.__dict__, "_describe_asr_for_test",
                        lambda post: "Девушка готовит ужин и болтает на кухне")
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H())
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "running"
        st = _wait_describe(c, p.id)
        assert st["state"] == "done", st
        assert st["description"] == "Девушка готовит ужин и болтает на кухне"
        # persisted for publish/edit renders
        assert (database.get_setting("desc:" + str(p.id))
                == "Девушка готовит ужин и болтает на кухне")
        # caption render: description is the FIRST block
        from app.api.ops import _description_prefix, _post_rendered_caption
        rc = _post_rendered_caption(p, {}, database, None)
        assert rc.text.startswith(
            "Девушка готовит ужин и болтает на кухне\n\n"), rc.text
        assert _description_prefix(p, database)


def test_describe_unavailable_is_honest(env, monkeypatch):
    """No runtime on this host → an honest error state, never a crash."""
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: False)
    posts = env["posts"]
    p = _seed_video(posts, msg_id=77102)
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H())
        assert r.status_code == 200, r.text
        st = _wait_describe(c, p.id)
        assert st["state"] == "error", st
        assert "недоступна" in (st.get("error") or ""), st
        assert st["available"] is False


def test_asr_json_parsing():
    """The piece parser handles the documented tinyasr_file_next format."""
    from app.core.asr import _text_from_json
    js = json.dumps([{"text": "Привет,", "start": 0.1, "end": 0.5},
                     {"text": "мир", "start": 0.6, "end": 0.9}])
    assert _text_from_json(js) == "Привет, мир"
    assert _text_from_json("not json") == ""
    assert _text_from_json(json.dumps({"text": "x"})) == "x"