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

def test_3220_fast_describe_uses_prefix_not_full_download(env, monkeypatch):
    """3.22.0 (owner: «не грузить всё видео, а только звук»): MTProto has no
    audio-only API, so fast mode transcribes the SAME range fetch the player
    seeks with — a few-MB prefix of the file, never the whole download. The
    scratch prefix file must not linger, and the mode must be persisted."""
    import app.api.ops as ops_mod
    from app.core import media_cache as mc_mod

    posts, database = env["posts"], env["db"]
    p = _seed_video(posts, msg_id=77103)

    calls = {"prefix": 0, "full": 0}

    async def _fake_prefix(client, document, length, **kw):
        calls["prefix"] += 1
        assert length > 0
        return b"\x00" * (1 << 20)   # 1 MiB prefix — plausible for the test

    async def _fake_full(*a, **kw):
        calls["full"] += 1
        raise AssertionError("fast mode must NOT download the whole file")

    monkeypatch.setattr(mc_mod, "fetch_prefix", _fake_prefix)
    monkeypatch.setattr(mc_mod, "get_or_download", _fake_full)
    # CI has no ffmpeg binary — the PCM extraction itself is faked below
    from app.core import frames as fr_mod
    monkeypatch.setattr(fr_mod, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    # the shared FakeTelegram._Msg carries no media attrs — attach a video
    # document so the fast branch has something to range-fetch (prod-realistic)
    from types import SimpleNamespace
    _tg = env["tg"]
    _orig_gm = _tg.get_messages

    async def _gm(chat, ids=None, limit=None):
        m = await _orig_gm(chat, ids=ids, limit=limit)
        _doc = SimpleNamespace(id=4242, size=400 * (1 << 20),
                               access_hash=1, file_reference=b"\x01",
                               attributes=[])
        if isinstance(m, list):
            for x in m:
                x.video = _doc
        elif m is not None:
            m.video = _doc
        return m

    monkeypatch.setattr(_tg, "get_messages", _gm)
    monkeypatch.setitem(ops_mod.__dict__, "_describe_extract_pcm_for_test",
                        lambda path: b"\x00" * 32000)
    monkeypatch.setitem(ops_mod.__dict__, "_describe_asr_for_test", None)
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: True)
    monkeypatch.setattr(asr_mod, "transcribe",
                        lambda pcm, lang="ru", title=None: "Ой, американцы!")

    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H(),
                   json={"mode": "fast"})
        assert r.status_code == 200, r.text
        st = _wait_describe(c, p.id)
        assert st["state"] == "done", st
        assert st["description"] == "Ой, американцы!"
        assert st["mode"] == "fast"
        assert calls["prefix"] == 1
        assert calls["full"] == 0
        assert database.get_setting("desc:" + str(p.id)) == "Ой, американцы!"
        assert database.get_setting("descmode:" + str(p.id)) == "fast"
        # scratch prefix cleaned up
        fast_files = list((env["frames_dir"].parent / "media-cache").glob("*-fast.mp4"))
        assert fast_files == []


def test_3220_full_describe_mode_is_default(env, monkeypatch):
    """No body / mode=full → the whole-file media cache path (unchanged)."""
    import app.api.ops as ops_mod
    from app.core import media_cache as mc_mod

    posts = env["posts"]
    p = _seed_video(posts, msg_id=77104)

    async def _fake_full(client, file_id, cache_dir, **kw):
        vp = cache_dir / f"{p.id}-full.mp4"
        vp.write_bytes(b"\x00" * 1024)
        return vp

    monkeypatch.setattr(mc_mod, "get_or_download", _fake_full)
    from app.core import frames as fr_mod
    monkeypatch.setattr(fr_mod, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    monkeypatch.setattr(mc_mod, "fetch_prefix",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("default mode must not fetch a prefix")))
    monkeypatch.setitem(ops_mod.__dict__, "_describe_extract_pcm_for_test",
                        lambda path: b"\x00" * 32000)
    monkeypatch.setitem(ops_mod.__dict__, "_describe_asr_for_test", None)
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: True)
    monkeypatch.setattr(asr_mod, "transcribe", lambda pcm, lang="ru", title=None: "полный текст")

    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H())
        assert r.status_code == 200, r.text
        st = _wait_describe(c, p.id)
        assert st["state"] == "done", st
        assert st["mode"] == "full"
        assert st["description"] == "полный текст"


def test_3220_video_without_audio_is_honest_empty(env, monkeypatch):
    """Prod probe (post 2225): some clips have NO audio track — ffmpeg
    fails with «does not contain any stream». That must be an honest EMPTY
    description (state=done, text=''), never a scary pipeline error."""
    import app.api.ops as ops_mod
    from app.core import frames as fr_mod
    from app.core import media_cache as mc_mod

    posts = env["posts"]
    p = _seed_video(posts, msg_id=77105)

    async def _fake_prefix(client, document, length, **kw):
        return b"\x00" * (1 << 20)

    monkeypatch.setattr(mc_mod, "fetch_prefix", _fake_prefix)
    monkeypatch.setattr(fr_mod, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    # the seam mirrors the new stderr classification: extract returns b""
    monkeypatch.setitem(ops_mod.__dict__, "_describe_extract_pcm_for_test",
                        lambda path: b"")
    monkeypatch.setitem(ops_mod.__dict__, "_describe_asr_for_test", None)
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: True)
    monkeypatch.setattr(asr_mod, "transcribe",
                        lambda pcm, lang="ru", title=None: "НЕ ДОЛЖНО")

    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H(),
                   json={"mode": "fast"})
        assert r.status_code == 200, r.text
        st = _wait_describe(c, p.id)
        assert st["state"] == "done", st
        assert st["description"] == ""
        assert st["mode"] == "fast"


def test_3222_fast_empty_never_clobbers_saved_description(env, monkeypatch):
    """Prod probe (post 2166): the fast (first-minutes) transcript came out
    EMPTY while a FULL description was already saved — the saved text must
    survive untouched (mode reported as full)."""
    import app.api.ops as ops_mod
    from app.core import frames as fr_mod
    from app.core import media_cache as mc_mod

    posts, database = env["posts"], env["db"]
    p = _seed_video(posts, msg_id=77106)
    database.set_setting("desc:" + str(p.id), "Ой, американцы!")
    database.set_setting("descmode:" + str(p.id), "full")

    async def _fake_prefix(client, document, length, **kw):
        return b"\x00" * (1 << 20)

    monkeypatch.setattr(mc_mod, "fetch_prefix", _fake_prefix)
    monkeypatch.setattr(fr_mod, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    monkeypatch.setitem(ops_mod.__dict__, "_describe_extract_pcm_for_test",
                        lambda path: b"")   # no audible speech in the prefix
    monkeypatch.setitem(ops_mod.__dict__, "_describe_asr_for_test", None)
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: True)
    monkeypatch.setattr(asr_mod, "transcribe",
                        lambda pcm, lang="ru", title=None: "НЕ ДОЛЖНО")

    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H(),
                   json={"mode": "fast"})
        assert r.status_code == 200, r.text
        st = _wait_describe(c, p.id)
        assert st["state"] == "done", st
        assert st["description"] == "Ой, американцы!"
        assert st["mode"] == "full"
        assert database.get_setting("desc:" + str(p.id)) == "Ой, американцы!"
        assert database.get_setting("descmode:" + str(p.id)) == "full"


def test_3223_second_fast_describe_is_zero_network(env, monkeypatch):
    """Owner: «чтобы не грузить каждый раз видео». The 3.22.3 prefix cache
    must serve a REPEATED fast description from disk: fetch_prefix fires
    exactly once across two runs, and the cached file exists afterwards."""
    import app.api.ops as ops_mod
    from app.core import media_cache as mc_mod
    from app.core import frames as fr_mod

    posts, database = env["posts"], env["db"]
    p = _seed_video(posts, msg_id=77107)

    calls = {"prefix": 0}

    async def _fake_prefix(client, document, length, **kw):
        calls["prefix"] += 1
        return b"\x00" * (1 << 20)

    monkeypatch.setattr(mc_mod, "fetch_prefix", _fake_prefix)
    monkeypatch.setattr(fr_mod, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    from types import SimpleNamespace
    _tg = env["tg"]
    _orig_gm = _tg.get_messages

    async def _gm(chat, ids=None, limit=None):
        m = await _orig_gm(chat, ids=ids, limit=limit)
        _doc = SimpleNamespace(id=4243, size=400 * (1 << 20),
                               access_hash=1, file_reference=b"\x01",
                               attributes=[])
        if isinstance(m, list):
            for x in m:
                x.video = _doc
        elif m is not None:
            m.video = _doc
        return m

    monkeypatch.setattr(_tg, "get_messages", _gm)
    monkeypatch.setitem(ops_mod.__dict__, "_describe_extract_pcm_for_test",
                        lambda path: b"\x00" * 32000)
    monkeypatch.setitem(ops_mod.__dict__, "_describe_asr_for_test", None)
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: True)
    monkeypatch.setattr(asr_mod, "transcribe",
                        lambda pcm, lang="ru", title=None: "ок")

    with TestClient(env["app"]) as c:
        for run in (1, 2):
            r = c.post(f"/api/posts/{p.id}/describe", headers=H(),
                       json={"mode": "fast"})
            assert r.status_code == 200, r.text
            st = _wait_describe(c, p.id)
            assert st["state"] == "done", st
        assert calls["prefix"] == 1, (
            "run 2 must be served from the on-disk prefix cache")
        cached = list(
            (env["frames_dir"].parent / "media-cache" / "prefixes"
             ).glob("prefix-*.bin"))
        assert len(cached) == 1 and cached[0].stat().st_size == 1 << 20


def test_3260_fast_describe_probes_deeper_windows(env, monkeypatch):
    """3.26.0 (owner: «в начале видео вообще редко говорят»): when the
    leading window has no speech, fast mode probes TWO deeper byte-range
    windows (33%/66%) — still range fetches, never a full download — and
    the first window WITH speech wins."""
    import app.api.ops as ops_mod
    from app.core import media_cache as mc_mod

    posts, database = env["posts"], env["db"]
    p = _seed_video(posts, msg_id=77199)

    calls = {"prefix": []}

    async def _fake_prefix(client, document, length, **kw):
        calls["prefix"].append(kw.get("offset", 0))
        assert length > 0
        return b"\x00" * (1 << 20)

    async def _fake_full(*a, **kw):
        raise AssertionError("window probes must NOT download the whole file")

    monkeypatch.setattr(mc_mod, "fetch_prefix", _fake_prefix)
    monkeypatch.setattr(mc_mod, "get_or_download", _fake_full)
    from app.core import frames as fr_mod
    monkeypatch.setattr(fr_mod, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    from types import SimpleNamespace
    _tg = env["tg"]
    _orig_gm = _tg.get_messages

    async def _gm(chat, ids=None, limit=None):
        m = await _orig_gm(chat, ids=ids, limit=limit)
        _doc = SimpleNamespace(id=4243, size=400 * (1 << 20),
                               access_hash=1, file_reference=b"\x01",
                               attributes=[])
        if isinstance(m, list):
            for x in m:
                x.video = _doc
        elif m is not None:
            m.video = _doc
        return m

    monkeypatch.setattr(_tg, "get_messages", _gm)
    monkeypatch.setitem(ops_mod.__dict__, "_describe_extract_pcm_for_test",
                        lambda path: b"\x00" * 32000)
    from app.core import asr as asr_mod
    monkeypatch.setattr(asr_mod, "available", lambda: True)
    seen = {"n": 0}

    def _transcribe(pcm, lang="ru", title=None):
        seen["n"] += 1
        # window 0 = silence/music; the 33% window has the speech
        return "" if seen["n"] == 1 else "речь на 33% позиции"

    monkeypatch.setattr(asr_mod, "transcribe", _transcribe)

    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/describe", headers=H(),
                   json={"mode": "fast"})
        assert r.status_code == 200, r.text
        st = _wait_describe(c, p.id)
        assert st["state"] == "done", st
        assert st["description"] == "речь на 33% позиции"
    # probe 0, then the 33% window (~133 MiB offset for a 400 MiB file);
    # speech found in w33 => the 66% probe never runs
    assert len(calls["prefix"]) == 2
    assert calls["prefix"][0] == 0
    assert calls["prefix"][1] == ((400 * (1 << 20)) // 3) & ~1023
    assert database.get_setting("desc:" + str(p.id)) == "речь на 33% позиции"
