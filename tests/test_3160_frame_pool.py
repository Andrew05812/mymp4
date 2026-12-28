"""3.16.0: frame pool — offline-instant regeneration.

Owner (5th filing): «перегенерация и сама генерация кадров должна быть
мгновенной». MTProto cannot fetch an arbitrary byte range, but the video
is downloaded ONCE at intake anyway — so extract a small POOL of frame
moments from that one file, and manual regeneration SWITCHES between the
ready moments with zero network I/O.

1. frames.extract_pool probes the duration, extracts ~3 moments and
   writes a sidecar JSON next to the frames.
2. POST /api/posts/{id}/regenerate-frame rotates through the pool with
   NO download when the pool exists (fast path); it falls back to the
   download path only when the pool is missing/empty.
"""
import json
import time

from fastapi.testclient import TestClient

from tests.test_3157_latency_publish import env, _seed_video  # noqa: F401

BOT = "TEST:BOT"
OWNER = 123


def _init_data() -> str:
    import hashlib
    import hmac
    from urllib.parse import urlencode

    data = {"user": json.dumps({"id": OWNER, "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H() -> dict:
    return {"X-Init-Data": _init_data()}


# ------------------------------------------------------------------ unit
def test_extract_pool_moments_and_sidecar(tmp_path, monkeypatch):
    from app.core import frames

    monkeypatch.setattr(frames, "probe_duration", lambda p: 100.0)
    # CI runners have no ffmpeg binary; extract_frame is stubbed below, so
    # only the presence check needs neutralising.
    monkeypatch.setattr(frames, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    calls = []

    def fake_extract(video_path, *, out_dir, post_id, at_seconds,
                     fmt="jpg", final_name=None, **kw):
        from pathlib import Path
        calls.append((round(at_seconds, 1), final_name))
        name = final_name or f"frame-{post_id}.{fmt}"
        final = Path(out_dir) / name
        final.write_bytes(b"x")
        return frames.FrameResult(path=str(final), width=640, height=360,
                                  at_seconds=at_seconds)

    monkeypatch.setattr(frames, "extract_frame", fake_extract)

    res = frames.extract_pool("/fake/video.mp4", out_dir=str(tmp_path),
                              post_id=42)
    assert len(res) >= 2
    # moments must be spread across the clip, inside the safe band
    ts = [r.at_seconds for r in res]
    assert ts == sorted(ts)
    assert all(5.0 <= t <= 95.0 for t in ts), ts
    # distinct slot names, sidecar written
    names = [c[1] for c in calls]
    assert len(set(names)) == len(names)
    assert all(n.startswith("frame-42-") for n in names)
    pool = frames.load_pool(tmp_path, 42)
    assert [p["at_seconds"] for p in pool] == ts


def test_load_pool_missing_is_empty(tmp_path):
    from app.core import frames
    assert frames.load_pool(tmp_path, 999) == []


def test_extract_pool_total_overrides_probed_duration(tmp_path, monkeypatch):
    """3.21.0: a PARTIAL (prefix) file still reports the FULL clip duration
    in its metadata, so the default fractions all fall beyond the fetched
    bytes and every moment failed (prod: «no pool moments could be
    extracted» — «новый кадр не добавляется»). `total` pins the moments
    INSIDE the covered seconds; probe_duration must not even be consulted."""
    from app.core import frames

    def _boom(p):
        raise AssertionError("probe_duration must be skipped when total is set")

    monkeypatch.setattr(frames, "probe_duration", _boom)
    monkeypatch.setattr(frames, "find_ffmpeg", lambda *a, **k: "ffmpeg")
    calls = []

    def fake_extract(video_path, *, out_dir, post_id, at_seconds,
                     fmt="jpg", final_name=None, **kw):
        from pathlib import Path
        calls.append(round(at_seconds, 1))
        final = Path(out_dir) / (final_name or f"frame-{post_id}.{fmt}")
        final.write_bytes(b"x")
        return frames.FrameResult(path=str(final), width=640, height=360,
                                  at_seconds=at_seconds)

    monkeypatch.setattr(frames, "extract_frame", fake_extract)

    # prefix covers 26s (prod case: 13.6 MB of a 447 s clip)
    res = frames.extract_pool("/fake/prefix.mp4", out_dir=str(tmp_path),
                              post_id=77, total=26.0)
    assert res
    # every moment is INSIDE the covered budget
    assert all(0 < t <= 26.0 for t in calls), calls
    pool = frames.load_pool(tmp_path, 77)
    assert [p["at_seconds"] for p in pool] == sorted(calls)

    # a meaningless tiny budget raises honestly (caller skips it)
    import pytest
    with pytest.raises(frames.FrameError):
        frames.extract_pool("/fake/prefix.mp4", out_dir=str(tmp_path),
                            post_id=78, total=1.0)


# ------------------------------------------------------- API fast path
def test_regen_rotates_pool_without_download(env):
    posts = env["posts"]
    frame_dir = env["frames_dir"]
    p = _seed_video(posts, msg_id=8801, source_id=950)

    # seed a 3-moment pool with real files + sidecar
    moments = []
    for k, t in ((0, 10.0), (1, 50.0), (2, 90.0)):
        f = frame_dir / f"frame-{p.id}-p{k}.jpg"
        f.write_bytes(b"frame-bytes")
        moments.append({"path": str(f), "at_seconds": t})
    (frame_dir / f"frame-{p.id}.pool.json").write_text(
        json.dumps({"moments": moments}), encoding="utf-8")
    posts.set_frame(p.id, moments[0]["path"], source="auto")

    # NOTE: env has tg_client=None — WITHOUT the pool fast path the regen
    # body would fail with "frame generation unavailable". A 200 + done
    # state proves zero network I/O happened.
    seen = []
    with TestClient(env["app"]) as c:
        for expect in (moments[1]["path"], moments[2]["path"],
                       moments[0]["path"]):
            r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
            assert r.status_code == 200, r.text
            deadline = time.time() + 10
            st = {}
            while time.time() < deadline:
                st = c.get(f"/api/posts/{p.id}/frame-status",
                           headers=H()).json()
                if st.get("state") in ("done", "error"):
                    break
                time.sleep(0.05)
            assert st.get("state") == "done", st
            assert st.get("frame") == expect, (st, expect)
            seen.append(st.get("frame"))
    assert len(set(seen)) == 3, "each press must show a DIFFERENT moment"


def test_regen_falls_back_when_pool_missing(env):
    posts = env["posts"]
    p = _seed_video(posts, msg_id=8802, source_id=951)
    # no sidecar, tg_client=None -> the honest error, never a fake frame
    with TestClient(env["app"]) as c:
        r = c.post(f"/api/posts/{p.id}/regenerate-frame", headers=H())
        assert r.status_code == 200
        deadline = time.time() + 10
        st = {}
        while time.time() < deadline:
            st = c.get(f"/api/posts/{p.id}/frame-status", headers=H()).json()
            if st.get("state") in ("done", "error"):
                break
            time.sleep(0.05)
        assert st.get("state") == "error"
        # honest failure — never a fake frame; the exact wording depends on
        # the fixture client ("unavailable" vs "not available in context")
        assert st.get("detail")
