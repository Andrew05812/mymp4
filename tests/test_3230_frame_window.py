"""3.23.0 — window/batch frame regeneration (owner FR):

1. `window_moments` (pure): one frame with a window lands at a RANDOM
   offset inside it (repeating "Новый кадр" moves); count>1 spreads with
   EQUAL spacing; moments clamp to the clip duration; a batch without a
   window is an honest FrameError.
2. API: count>1 without a window -> 409; the window/count pass through to
   the regeneration body (seam).
"""
import time

from fastapi.testclient import TestClient

import app.api.ops as ops_mod
from app.core import frames
from tests.test_3157_latency_publish import env  # noqa: F401  (fixture)
from tests.test_3158_frame_resilience import H


# ---------------------------------------------------------------- helper
def test_window_moments_single_lands_inside_and_moves():
    hits = [frames.window_moments(60.0, 30, 1)[0] for _ in range(24)]
    assert all(45.0 <= x <= 75.0 for x in hits)
    assert len(set(hits)) > 1, "repeating must actually move (owner FR)"


def test_window_moments_batch_equal_spacing_and_clamp():
    m = frames.window_moments(100.0, 20, 5)
    assert m == [90.0, 95.0, 100.0, 105.0, 110.0]
    m = frames.window_moments(5.0, 20, 3, duration=10.0)
    assert m == [0.1, 5.0, 9.9], m


def test_window_moments_batch_needs_a_window():
    try:
        frames.window_moments(0.0, None, 3)
    except frames.FrameError:
        return
    raise AssertionError("a batch without a window must be an honest error")


# ------------------------------------------------------------------ API
def test_batch_without_window_is_409(env):  # noqa: F811
    from tests.test_3157_latency_publish import _seed_video
    p = _seed_video(env["posts"], msg_id=8199)
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(),
                   json={"count": 3})
        assert r.status_code == 409, r.text
        # 3.23.1 regression (prod probe): the rejected batch must NOT
        # leave the post locked as "already in progress".
        r2 = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(),
                    json={})
        assert r2.status_code == 200, r2.text


def test_window_and_count_pass_through_to_the_body(env, monkeypatch):  # noqa: F811
    from tests.test_3157_latency_publish import _seed_video

    p = _seed_video(env["posts"], msg_id=8123)
    seen: list[dict] = []

    async def fake_body(post_id, post, *, at_seconds=None, **kw):
        seen.append({"at_seconds": at_seconds, **kw})
        return {"at_seconds": 1.0, "published_updated": False,
                "publish_note": None}

    monkeypatch.setattr(ops_mod, "_regen_body_for_test", fake_body,
                        raising=False)
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H(),
                   json={"window_s": 30, "count": 4})
        assert r.status_code == 200, r.text
        for _ in range(60):
            if seen:
                break
            time.sleep(0.05)
        assert seen and seen[0].get("window_s") == 30
        assert seen[0].get("count") == 4
        assert seen[0].get("at_seconds") is None