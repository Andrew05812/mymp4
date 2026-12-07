"""3.7.6 §9 — safe, idempotent storage cleanup.

Covers the guarantees from the task:
  * only orphans removed; active + soft-deletable (recoverable) media/frames kept;
  * idempotent; empty/missing dirs safe; path-escape (symlink) protected;
  * never touches user data (data.db, session, avatars, operator backups,
    soft-deleted posts' media);
  * restore-safety snapshots pruned to the newest N;
  * dry_run makes no changes;
  * endpoints: report (auth) + clean (owner-only, 403 for non-owner).
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import storage


# --------------------------------------------------------------------------- #
# fixtures / helpers
# --------------------------------------------------------------------------- #
def _mkconn(tmp: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp / "db.sqlite"))
    conn.execute("CREATE TABLE posts(id INTEGER PRIMARY KEY, kind TEXT, deleted_at REAL)")
    conn.execute(
        "CREATE TABLE post_items(id INTEGER PRIMARY KEY, post_id INT, pos INT, "
        "media_type TEXT, file_ref TEXT, file_id TEXT)")
    return conn


def _seed(conn):
    """Active: post 1 (video) item(1,1,photo); post 2 (photo) item(2,1,photo),
    item(2,2,video). Soft-deleted: post 3 with item(3,1,photo). Orphan media
    would be (99,1)/(1,7). Orphan frame: frame-50."""
    conn.executemany(
        "INSERT INTO posts(id,kind,deleted_at) VALUES (?,?,?)",
        [(1, "video", None), (2, "photo", None), (3, "photo", 1700000000.0)])
    conn.executemany(
        "INSERT INTO post_items(post_id,pos,media_type) VALUES (?,?,?)",
        [(1, 1, "photo"), (2, 1, "photo"), (2, 2, "video"), (3, 1, "photo")])
    conn.commit()


def _media_file(tmp: Path, post_id, pos, mtype) -> Path:
    d = tmp / "media-cache"
    d.mkdir(exist_ok=True)
    f = d / storage.media_cache_name(post_id, pos, mtype)
    f.write_bytes(b"img")
    return f


@pytest.fixture()
def store(tmp_path: Path):
    tmp = tmp_path
    conn = _mkconn(tmp)
    _seed(conn)
    # Active media
    a1 = _media_file(tmp, 1, 1, "photo")
    a2 = _media_file(tmp, 2, 1, "photo")
    a3 = _media_file(tmp, 2, 2, "video")
    # Soft-deleted post's media (must be KEPT — recoverable)
    sd = _media_file(tmp, 3, 1, "photo")
    # Orphan media (post/item gone)
    o1 = _media_file(tmp, 99, 1, "photo")
    o2 = _media_file(tmp, 1, 7, "photo")
    # Frames
    fd = tmp / "frames"
    fd.mkdir()
    f1 = fd / "frame-1.jpg"     # active video post
    f1.write_bytes(b"frame")
    f50 = fd / "frame-50.jpg"   # orphan (no post 50)
    f50.write_bytes(b"frame")
    # Restore-safety snapshots (8 -> keep 5, prune 3)
    for i in range(8):
        p = tmp / f"restore-safety-20261201-00000{i}.db"
        p.write_bytes(b"r")
        os.utime(p, (1000 + i, 1000 + i))
    # Retained user data that must NEVER be touched
    (tmp / "data.db").write_bytes(b"DB")
    (tmp / "session.session").write_bytes(b"SES")
    av = tmp / "avatars"; av.mkdir(); (av / "a.jpg").write_bytes(b"av")
    op = tmp / "backups"  # operator backups dir (must be ignored entirely)
    op.mkdir(); (op / "tg.db").write_bytes(b"op")
    return {
        "tmp": tmp, "conn": conn,
        "active": [a1, a2, a3], "softdeleted": sd,
        "orphan_media": [o1, o2], "orphan_frame": f50, "active_frame": f1,
    }


# --------------------------------------------------------------------------- #
# core behaviour
# --------------------------------------------------------------------------- #
def test_report_counts(store):
    rep = storage.storage_report(store["conn"], store["tmp"])
    assert rep["media_cache"]["count"] == 6      # 3 active + 1 soft + 2 orphan
    assert rep["media_cache"]["orphan_count"] == 2
    assert rep["frames"]["count"] == 2
    assert rep["frames"]["orphan_count"] == 1
    assert rep["restore_safety"]["count"] == 8
    assert rep["restore_safety"]["prunable_count"] == 3
    assert rep["db_bytes"] >= 2                  # data.db present
    assert rep["disk_free"] is None or rep["disk_free"] >= 0


def test_clean_removes_only_orphans(store):
    res = storage.clean_storage(store["conn"], store["tmp"])
    # active + soft-deleted media all survive
    for f in store["active"] + [store["softdeleted"]]:
        assert f.is_file(), f.name
    assert store["active_frame"].is_file()
    # orphans gone
    for f in store["orphan_media"] + [store["orphan_frame"]]:
        assert not f.is_file(), f.name
    assert res["removed_count"] == 6             # 2 media + 1 frame + 3 restore-safety


def test_clean_never_touches_user_data(store):
    storage.clean_storage(store["conn"], store["tmp"])
    assert (store["tmp"] / "data.db").is_file()
    assert (store["tmp"] / "session.session").is_file()
    assert (store["tmp"] / "avatars" / "a.jpg").is_file()
    assert (store["tmp"] / "backups" / "tg.db").is_file()   # operator backups untouched


def test_clean_idempotent(store):
    first = storage.clean_storage(store["conn"], store["tmp"])
    second = storage.clean_storage(store["conn"], store["tmp"])
    assert first["removed_count"] == 6
    assert second["removed_count"] == 0
    # no active file lost on the second pass
    for f in store["active"] + [store["softdeleted"], store["active_frame"]]:
        assert f.is_file()


def test_clean_empty_and_missing_dirs(tmp_path):
    conn = _mkconn(tmp_path)
    _seed(conn)
    # no media-cache / frames dirs at all -> no crash, 0 orphans, prunes safety
    (tmp_path / "restore-safety-20261201-000000.db").write_bytes(b"r")
    res = storage.clean_storage(conn, tmp_path)
    assert res["removed_count"] == 0             # only 1 restore-safety (< keep 5)
    assert res["removed_media"] == [] and res["removed_frames"] == []
    # missing data dir entirely -> report is safe
    rep = storage.storage_report(conn, tmp_path / "nope")
    assert rep["media_cache"]["count"] == 0 and rep["frames"]["count"] == 0


def test_dry_run_makes_no_changes(store):
    before = {p.name for p in store["tmp"].iterdir()}
    res = storage.clean_storage(store["conn"], store["tmp"], dry_run=True)
    assert res["dry_run"] is True
    assert res["removed_count"] == 6
    # nothing actually removed
    assert all(f.is_file() for f in store["orphan_media"] + [store["orphan_frame"]])
    assert len(list(store["tmp"].glob("restore-safety-*.db"))) == 8
    assert before == {p.name for p in store["tmp"].iterdir()}


def test_restore_safety_prune_keeps_newest(tmp_path):
    conn = _mkconn(tmp_path); _seed(conn)
    for i in range(7):
        p = tmp_path / f"restore-safety-20261201-00000{i}.db"
        p.write_bytes(b"r"); os.utime(p, (100 + i, 100 + i))
    removed = storage.prune_restore_safety(tmp_path, keep=3)
    left = sorted(p.name for p in tmp_path.glob("restore-safety-*.db"))
    assert len(left) == 3
    # the 3 newest (by mtime) survive
    assert left == [
        "restore-safety-20261201-000004.db",
        "restore-safety-20261201-000005.db",
        "restore-safety-20261201-000006.db"]
    assert len(removed) == 4
    # idempotent
    assert storage.prune_restore_safety(tmp_path, keep=3) == []


def test_symlink_escape_is_protected(store):
    """A symlink inside media-cache pointing OUTSIDE the dir must not be deleted,
    and its target must survive."""
    outside = store["tmp"].parent / "precious_target.bin"
    outside.write_bytes(b"precious")
    link = store["tmp"] / "media-cache" / "escape-link.jpg"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")
    storage.clean_storage(store["conn"], store["tmp"])
    assert outside.is_file(), "symlink target outside the data dir must survive"


def test_orphan_detection_ignores_weird_files(store):
    """Non-cache files in media-cache (no matching expected name) are treated as
    orphans only if unrecognised; a real but unrecognised name is still removed.
    Here: a random junk file (no post mapping) is an orphan -> removed."""
    junk = store["tmp"] / "media-cache" / "deadbeefcafebabe12345678.jpg"
    junk.write_bytes(b"junk")
    res = storage.clean_storage(store["conn"], store["tmp"])
    assert not junk.is_file()
    assert res["removed_media"].count(junk.name) == 1


# --------------------------------------------------------------------------- #
# endpoint wiring (owner-gated)
# --------------------------------------------------------------------------- #
def test_endpoints_report_and_owner_gate(tmp_path):
    import importlib.util
    e2e_dir = ROOT / "tests" / "e2e"
    if str(e2e_dir) not in sys.path:
        sys.path.insert(0, str(e2e_dir))
    spec = importlib.util.spec_from_file_location(
        "fixture_app_376", e2e_dir / "fixture_app.py")
    fix = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fix)
    from fastapi.testclient import TestClient

    owner = fix.OWNER_ID
    app = fix.make_app(tmp_path / "ep", owner_id=owner)
    client = TestClient(app)

    rep = client.get("/api/storage", headers={"X-Init-Data": fix.init_data(owner_id=owner)})
    assert rep.status_code == 200
    body = rep.json()
    for key in ("db_bytes", "frames", "media_cache", "restore_safety", "disk_free"):
        assert key in body

    # clean is owner-only
    non_owner = client.post(
        "/api/storage/clean", json={"dry_run": True},
        headers={"X-Init-Data": fix.init_data(owner_id=111111111)})
    assert non_owner.status_code == 403

    owner_clean = client.post(
        "/api/storage/clean", json={"dry_run": True},
        headers={"X-Init-Data": fix.init_data(owner_id=owner)})
    assert owner_clean.status_code == 200
    assert "removed_count" in owner_clean.json()
