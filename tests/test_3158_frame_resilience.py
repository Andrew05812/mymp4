"""3.15.8: manual frame-regeneration resilience.

Owner batch: «генерация нового кадра не работает — постоянно какая-то
ошибка». Prod journal (26.12): FIVE concurrent full-video downloads
through the single MTProxy channel starved each other (and the owner's
video streaming) — no completion for 7+ minutes, while the UI toasted an
error on any single flaky status poll.

These tests pin the server-side cap: at most _REGEN_CONCURRENCY regens
run at once; the rest wait their turn and then finish honestly.
"""
import asyncio
import threading
import time

from fastapi.testclient import TestClient

import app.api.ops as ops_mod
from tests.test_3157_latency_publish import env  # noqa: F401  (fixture)


def _init_data(uid: int | None = None) -> str:
    import hashlib
    import hmac
    import json
    from urllib.parse import urlencode

    from tests.test_3157_latency_publish import BOT, OWNER
    data = {"user": json.dumps({"id": OWNER if uid is None else uid,
                                "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H() -> dict:
    return {"X-Init-Data": _init_data()}


def test_frame_regen_concurrency_is_capped(env, monkeypatch):  # noqa: F811
    from tests.test_3157_latency_publish import _seed_video

    posts = [_seed_video(env["posts"], msg_id=8001 + i, source_id=900 + i)
             for i in range(3)]
    entered: list[int] = []
    release = threading.Event()

    async def fake_body(post_id, p, *, at_seconds=None):
        entered.append(post_id)
        while not release.is_set():
            await asyncio.sleep(0.01)
        return {"at_seconds": 1.0, "published_updated": False,
                "publish_note": None}

    monkeypatch.setattr(ops_mod, "_regen_body_for_test", fake_body,
                        raising=False)
    with TestClient(env["app"]) as c:
        for p in posts:
            r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
            assert r.status_code == 200, r.text
        # two slots fill; the third MUST wait
        deadline = time.time() + 10
        while len(entered) < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert len(entered) == 2, f"expected 2 running, got {entered}"
        time.sleep(0.3)
        assert len(entered) == 2, (
            "the third regeneration must wait for a free slot, not starve "
            f"the MTProxy channel: {entered}")
        release.set()
        # every task finishes honestly
        states = []
        deadline = time.time() + 10
        while time.time() < deadline:
            states = [c.get(f"/api/posts/{p.id}/frame-status",
                            headers=H()).json() for p in posts]
            if all(s.get("state") == "done" for s in states):
                break
            time.sleep(0.05)
        assert all(s.get("state") == "done" for s in states), states


def test_frame_regen_second_click_on_same_post_is_409(env, monkeypatch):  # noqa: F811
    """The per-post guard stays: one generation per post, a second click
    resumes instead of stacking (the UI polls on 409)."""
    from tests.test_3157_latency_publish import _seed_video

    p = _seed_video(env["posts"], msg_id=8101, source_id=950)
    release = threading.Event()

    async def fake_body(post_id, pp, *, at_seconds=None):
        while not release.is_set():
            await asyncio.sleep(0.01)
        return {"at_seconds": 2.0, "published_updated": False,
                "publish_note": None}

    monkeypatch.setattr(ops_mod, "_regen_body_for_test", fake_body,
                        raising=False)
    with TestClient(env["app"]) as c:
        r1 = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
        assert r1.status_code == 200, r1.text
        r2 = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
        assert r2.status_code == 409
        release.set()
        deadline = time.time() + 10
        st = {}
        while time.time() < deadline:
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") == "done":
                break
            time.sleep(0.05)
        assert st.get("state") == "done", st
