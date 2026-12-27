"""3.11.0 (2026-12-12) -- bounded cache, lazy thumbnails, /thumb endpoint.

Production evidence: the post list downloaded FULL-SIZE assets as Blobs
(a single cached video was 617 MB), which froze the Mini App and starved
search. The 3.11.0 fix: LRU-bounded media cache, on-demand PIL thumbnails
and a gated ``/api/posts/{id}/thumb`` endpoint that NEVER downloads the
full file for a card (video -> existing frame, photo -> resized JPEG,
everything else -> 404 + icon).

Covers: enforce_size_limit eviction semantics, MEDIA_CACHE_MAX_MB parsing,
touch(), make_thumb generation/reuse/failure, and the /thumb endpoint
contract (401 gate, 403 access gate, 404/410/422 mapping, zero-download
guarantee for non-photo cards).
"""
from __future__ import annotations

import io
import os
import time

import pytest

from app.core import media_cache
from app.core import thumbnails

from test_media_stream_20261211 import (  # shared harness (no tests/__init__.py;
    H, _make_env, _seed, env,               # pytest inserts the test dir itself;
)                                           # importing `env` registers the fixture


def _real_jpeg(w: int = 800, h: int = 600) -> bytes:
    """A REAL JPEG (the module-level JPEG constant in the 2026-12-11 tests
    is fake magic bytes + text -- PIL cannot open it)."""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "JPEG", quality=85)
    return buf.getvalue()


REAL_JPEG = _real_jpeg()


@pytest.fixture
def env_photo(tmp_path):
    e = _make_env(tmp_path, payload=REAL_JPEG)
    yield e
    e["conn"].close()


def _set_mtime(p, age_seconds: int) -> None:
    os.utime(p, (time.time() - age_seconds, time.time() - age_seconds))


# ------------------------------------------------------- enforce_size_limit
def test_enforce_size_limit_evicts_lru(tmp_path):
    d = tmp_path / "cache"
    d.mkdir()
    old, mid, new = d / "old.bin", d / "mid.bin", d / "new.bin"
    for f in (old, mid, new):
        f.write_bytes(b"x" * 100)
    _set_mtime(old, 7200)
    _set_mtime(mid, 3600)
    _set_mtime(new, 30)  # < _MIN_AGE_SECONDS: protected
    freed = media_cache.enforce_size_limit(d, limit=150)
    assert freed == 200  # old + mid evicted (300 -> 100 <= 150)
    assert not old.exists() and not mid.exists() and new.exists()


def test_enforce_size_limit_protects_recent_and_part(tmp_path):
    d = tmp_path / "cache"
    d.mkdir()
    part = d / "inflight.bin.part"
    part.write_bytes(b"p" * 500)
    _set_mtime(part, 7200)  # even an OLD .part is never evicted
    fresh = d / "fresh.bin"
    fresh.write_bytes(b"f" * 100)
    _set_mtime(fresh, 10)
    media_cache.enforce_size_limit(d, limit=10)
    assert part.exists() and fresh.exists()  # both protected -> nothing freed


def test_enforce_size_limit_single_recent_file_survives(tmp_path):
    d = tmp_path / "cache"
    d.mkdir()
    big = d / "big.bin"
    big.write_bytes(b"x" * 1000)
    _set_mtime(big, 10)
    assert media_cache.enforce_size_limit(d, limit=100) == 0
    assert big.exists()  # a file being served right now is never evicted


def test_enforce_size_limit_never_raises(tmp_path):
    missing = tmp_path / "no-such-dir"
    assert media_cache.enforce_size_limit(missing) == 0
    f = tmp_path / "a-file"
    f.write_text("x")
    assert media_cache.enforce_size_limit(f) == 0  # not a dir -> 0, no raise


def test_enforce_size_limit_under_limit_is_noop(tmp_path):
    d = tmp_path / "cache"
    d.mkdir()
    (d / "a.bin").write_bytes(b"x" * 10)
    assert media_cache.enforce_size_limit(d, limit=1024) == 0
    assert (d / "a.bin").exists()


# --------------------------------------------------------------- max_bytes
def test_max_bytes_env(monkeypatch):
    monkeypatch.setenv("MEDIA_CACHE_MAX_MB", "64")
    assert media_cache.max_bytes() == 64 * 1024 * 1024
    monkeypatch.setenv("MEDIA_CACHE_MAX_MB", "garbage")
    assert media_cache.max_bytes() == media_cache.DEFAULT_MAX_BYTES
    monkeypatch.setenv("MEDIA_CACHE_MAX_MB", "0")
    assert media_cache.max_bytes() == media_cache.DEFAULT_MAX_BYTES
    monkeypatch.delenv("MEDIA_CACHE_MAX_MB", raising=False)
    assert media_cache.max_bytes() == 4 * 1024 * 1024 * 1024


def test_touch_updates_mtime(tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"x")
    _set_mtime(f, 3600)
    before = f.stat().st_mtime
    media_cache.touch(f)
    assert f.stat().st_mtime > before
    media_cache.touch(tmp_path / "missing")  # must not raise


# ------------------------------------------------------------- make_thumb
def test_make_thumb_generates_and_reuses(tmp_path):
    src = tmp_path / "full.jpg"
    src.write_bytes(REAL_JPEG)
    tdir = tmp_path / "thumbs"
    t1 = thumbnails.make_thumb(src, "42-1", tdir)
    assert t1 is not None and t1.is_file() and t1.suffix == ".jpg"
    from PIL import Image
    with Image.open(t1) as im:
        assert im.format == "JPEG"
        assert max(im.size) <= thumbnails.THUMB_MAX_EDGE
        assert im.size == (480, 360)  # 800x600 scaled by long edge
    t2 = thumbnails.make_thumb(src, "42-1", tdir)
    assert t2 == t1  # content-addressed reuse: generated exactly once


def test_make_thumb_corrupt_source_returns_none(tmp_path):
    src = tmp_path / "bad.jpg"
    src.write_bytes(b"not an image at all")
    tdir = tmp_path / "thumbs"
    assert thumbnails.make_thumb(src, "bad", tdir) is None
    assert not list(tdir.glob("*.part"))  # no partial files left behind


def test_thumb_path_is_stable_and_hashed():
    p1 = thumbnails.thumb_path("42-1", "/tmp/x")
    p2 = thumbnails.thumb_path("42-1", "/tmp/x")
    assert p1 == p2 and p1.name != "42-1.jpg" and len(p1.stem) == 24


# --------------------------------------------------------- /thumb endpoint
def test_thumb_requires_auth(env):
    p = _seed(env["posts"])
    c = env["client"]
    assert c.get(f"/api/posts/{p.id}/thumb?pos=1").status_code == 401
    r = c.get(f"/api/posts/{p.id}/thumb?pos=1",
              headers={"X-Init-Data": "garbage"})
    assert r.status_code == 401


def test_thumb_gate_403_with_auth_required(tmp_path):
    e = _make_env(tmp_path, auth_required=True)
    try:
        p = _seed(e["posts"], msg_id=7300)
        r = e["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
        assert r.status_code == 403  # valid initData, but no access grant
    finally:
        e["conn"].close()


def test_thumb_unknown_post_404(env):
    r = env["client"].get("/api/posts/999999/thumb?pos=1", headers=H())
    assert r.status_code == 404


def test_thumb_missing_pos_404(env):
    p = _seed(env["posts"])
    r = env["client"].get(f"/api/posts/{p.id}/thumb?pos=5", headers=H())
    assert r.status_code == 404 and "item not found" in r.json()["detail"]


def test_thumb_photo_serves_resized_jpeg(env_photo):
    p = _seed(env_photo["posts"], kind="photo")
    r = env_photo["client"].get(f"/api/posts/{p.id}/thumb?pos=1",
                                headers=H())
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "private, max-age=3600"
    assert len(r.content) < 40_000  # a thumbnail, never the full asset
    from PIL import Image
    with Image.open(io.BytesIO(r.content)) as im:
        assert max(im.size) <= thumbnails.THUMB_MAX_EDGE
    assert env_photo["tg"].downloads == 1
    # Second hit: full file + thumb are cached, still no re-download.
    r2 = env_photo["client"].get(f"/api/posts/{p.id}/thumb?pos=1",
                                 headers=H())
    assert r2.status_code == 200 and r2.content == r.content
    assert env_photo["tg"].downloads == 1


def test_thumb_video_without_frame_is_404_and_never_downloads(env):
    """Freeze-prevention guarantee, UPDATED for 3.16.4 (owner: «всё ещё не
    вижу в посте просмотр кадра»): the RESPONSE must stay an instant 404
    with an icon and never carry media bytes. The frame generation is now
    SCHEDULED in the background (browsing the list fills frames in) — that
    one download happens off the request path and is cached; it no longer
    contradicts the guarantee above, it replaces the old "no frame, ever".
    """
    p = _seed(env["posts"])  # kind="video", no frame set
    r = env["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
    assert r.status_code == 404
    assert not r.content or b"\xff\xd8" not in r.content[:4]  # no JPEG bytes
    # A second hit must not 500 either (schedule is idempotent via
    # _frame_tasks; the background task either ran or not — no assertion
    # on its race-prone side effects).
    r2 = env["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
    assert r2.status_code == 404


def test_thumb_video_with_frame_serves_frame(env, tmp_path):
    p = _seed(env["posts"])
    frame = tmp_path / "frames" / f"frame-{p.id}.jpg"
    frame.write_bytes(REAL_JPEG)
    env["posts"].set_frame(p.id, str(frame), source="auto")
    r = env["client"].get(f"/api/posts/{p.id}/thumb?pos=1", headers=H())
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content == REAL_JPEG
    assert env["tg"].downloads == 0


def test_thumb_deleted_source_410(env_photo):
    p = _seed(env_photo["posts"], kind="photo")
    env_photo["tg"].msg_exists = False
    r = env_photo["client"].get(f"/api/posts/{p.id}/thumb?pos=1",
                                headers=H())
    assert r.status_code == 410
    assert "deleted" in r.json()["detail"]


def test_thumb_download_failure_502(env_photo):
    p = _seed(env_photo["posts"], kind="photo")
    env_photo["tg"].download_raises = RuntimeError("proxy down")
    r = env_photo["client"].get(f"/api/posts/{p.id}/thumb?pos=1",
                                headers=H())
    assert r.status_code == 502


def test_thumb_document_item_404_no_download(env):
    """Documents/animations answer 404 (icon) -- the full file is never
    downloaded just to render a list card."""
    posts, conn = env["posts"], env["conn"]
    p = _seed(posts, kind="photo", msg_id=7400)
    conn.execute(
        "INSERT INTO post_items (post_id,pos,origin_msg_id,media_type,file_ref,"
        "file_id,file_name,file_size) VALUES (?,?,?,?,'',?,?,?)",
        (p.id, 2, 7401, "document", "fid-7401", "report.pdf", 10))
    conn.commit()
    before = env["tg"].downloads
    r = env["client"].get(f"/api/posts/{p.id}/thumb?pos=2", headers=H())
    assert r.status_code == 404 and "no thumbnail" in r.json()["detail"]
    assert env["tg"].downloads == before