"""3.16.3: current-frame visibility + the sources-tab tap beacon.

Owner: «пусть в мини апп отображается этот нынешний кадр» (the WebView
cached the OLD frame for an hour — frames are now no-store) and the
7th filing on the sources tab (fresh builds now leave a server-side
proof-of-tap via /api/sources/tap).
"""
import json
import time

from fastapi.testclient import TestClient

from tests.test_3157_latency_publish import env, _seed_video  # noqa: F401

BOT = "TEST:BOT"
OWNER = 123


def H() -> dict:
    import hashlib
    import hmac
    from urllib.parse import urlencode
    data = {"user": json.dumps({"id": OWNER, "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return {"X-Init-Data": urlencode(data)}


def test_frame_thumb_is_no_store(env):
    """A regenerated frame must NEVER come from a shared HTTP cache: the
    owner reported seeing the OLD frame after «Новый кадр»."""
    posts, frames_dir = env["posts"], env["frames_dir"]
    p = _seed_video(posts, msg_id=8802, source_id=952)
    frame = frames_dir / f"frame-{p.id}.jpg"
    frame.write_bytes(b"\xff\xd8OLD")
    posts.set_frame(p.id, str(frame), source="manual")
    with TestClient(env["app"]) as c:
        r = c.get(f"/api/posts/{p.id}/thumb", params={"pos": 1},
                  headers={"X-Init-Data": H()["X-Init-Data"]})
        assert r.status_code == 200, r.text
        cc = r.headers.get("cache-control", "")
        assert "no-store" in cc, cc
        # the frame CHANGED on disk -> the next fetch must return the new one
        frame.write_bytes(b"\xff\xd8NEW")
        r2 = c.get(f"/api/posts/{p.id}/thumb", params={"pos": 1},
                   headers={"X-Init-Data": H()["X-Init-Data"]})
        assert r2.content == b"\xff\xd8NEW"


def test_source_tap_beacon_is_audited(env):
    """The tap beacon writes an admin_audit row so «did the fresh UI handle
    the owner's tap» is answerable from the server alone."""
    conn = env["conn"]
    before = conn.execute(
        "SELECT COUNT(*) FROM admin_audit WHERE action='source.tap'"
    ).fetchone()[0]
    with TestClient(env["app"]) as c:
        r = c.post("/api/sources/tap", headers=H(),
                   json={"id": -1002123508241, "url": "https://t.me/c/2123508241"})
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True}
    after = conn.execute(
        "SELECT target, detail FROM admin_audit "
        "WHERE action='source.tap' ORDER BY id DESC LIMIT 1").fetchone()
    assert after is not None
    assert after[0] == "-1002123508241"
    assert "t.me/c/" in (after[1] or "")
    assert after[0]  # not empty


def test_source_tap_requires_auth(env):
    with TestClient(env["app"]) as c:
        r = c.post("/api/sources/tap", json={"id": 1, "url": ""})
        assert r.status_code in (401, 403), r.text