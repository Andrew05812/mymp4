"""Storage diagnostics + safe, idempotent cleanup (3.7.6, task §9).

The goal is to stop *unbounded accumulation of regenerable/leftover files*
without ever touching user data. Two categories:

RETAINED (never auto-removed)
    data.db (+ -wal / -shm), session.session, avatars/, the operator backups
    under ``~/backups/tg-video`` (a separate directory this module never opens),
    and any media-cache file / frame that still maps to an item or post.
    Media for a *soft-deleted* post is retained: the post is recoverable
    (``posts.restore``), so its assets must stay available.

CLEANABLE (regenerable or unbounded leftovers)
    restore-safety-*.db     safety snapshots written by ``restore_plan`` on every
                            restore; unbounded. Keep the newest ``KEEP_RESTORE``.
    media-cache/*.<ext>     a file whose ``(post_id, pos)`` no longer maps to any
                            ``post_items`` row (e.g. an album member removed on
                            re-capture). Re-downloadable by ``file_id``.
    frames/frame-*.jpg      a frame whose ``post_id`` no longer exists in ``posts``.
                            Regeneratable.

Safety properties:
    * Only orphans are removed — a file in use by an active request maps to an
      active item/post, so it is never selected.
    * Idempotent: running twice (or with an empty/missing dir) is a no-op.
    * Path-escape safe: every removed path is verified to live inside its
      data directory before unlink.
    * No TTL on user media: retention is structural (does the record exist?),
      never a time heuristic.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path

from app.core import media_cache  # reuse the on-disk cache extension map

log = logging.getLogger(__name__)

_KEEP_RESTORE_DEFAULT = 5
_FRAME_RE = re.compile(r"^frame-(\d+)\.(?:jpg|jpeg|png)$")


def media_cache_name(post_id: int, pos: int, media_type: str) -> str:
    """On-disk cache filename for (post_id, pos) — mirrors media_cache.get_or_download."""
    key = f"{post_id}-{pos}"
    base = hashlib.sha1(key.encode("utf-8")).hexdigest()[:24]
    return base + media_cache._EXT.get(media_type, ".bin")


def _disk_bytes(path: Path) -> int:
    if not path.is_dir():
        return 0
    total = 0
    for f in path.iterdir():
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            pass
    return total


def _dir_files(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    out = []
    try:
        for f in path.iterdir():
            if f.is_file():
                out.append(f)
    except OSError:
        pass
    return out


def expected_media_names(conn) -> set[str]:
    """Cache filenames that correspond to a still-present post_item.

    Soft-deleted posts keep their post_items rows, so their media is included
    here and therefore retained.
    """
    rows = conn.execute(
        "SELECT post_id, pos, media_type FROM post_items").fetchall()
    return {media_cache_name(pid, pos, mt) for pid, pos, mt in rows}


def active_post_ids(conn) -> set[int]:
    return {r[0] for r in conn.execute("SELECT id FROM posts").fetchall()}


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def find_orphan_media(conn, data_dir) -> list[Path]:
    data_dir = Path(data_dir)
    media_dir = data_dir / "media-cache"
    expected = expected_media_names(conn)
    orphans = []
    for f in _dir_files(media_dir):
        if f.name not in expected and _inside(f, media_dir):
            orphans.append(f)
    return orphans


def find_orphan_frames(conn, data_dir) -> list[Path]:
    data_dir = Path(data_dir)
    frame_dir = data_dir / "frames"
    pids = active_post_ids(conn)
    orphans = []
    for f in _dir_files(frame_dir):
        m = _FRAME_RE.match(f.name)
        if m and int(m.group(1)) not in pids and _inside(f, frame_dir):
            orphans.append(f)
    return orphans


def find_prunable_restore_safety(data_dir, keep: int = _KEEP_RESTORE_DEFAULT) -> list[Path]:
    """restore-safety-*.db older than the newest ``keep`` (newest kept)."""
    data_dir = Path(data_dir)
    files = [f for f in data_dir.glob("restore-safety-*.db") if f.is_file()]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return files[keep:]


def storage_report(conn, data_dir) -> dict:
    """Read-only diagnostics: sizes + counts + orphan counts + disk free."""
    data_dir = Path(data_dir)
    db = data_dir / "data.db"
    db_bytes = 0
    for side in ("", "-wal", "-shm"):
        p = data_dir / (db.name + side)
        try:
            if p.is_file():
                db_bytes += p.stat().st_size
        except OSError:
            pass
    frames_dir = data_dir / "frames"
    media_dir = data_dir / "media-cache"
    rs = sorted(data_dir.glob("restore-safety-*.db"),
                key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    free = total = None
    try:
        st = os.statvfs(str(data_dir))
        free = st.f_bavail * st.f_frsize
        total = st.f_blocks * st.f_frsize
    except (OSError, AttributeError):
        pass
    om = find_orphan_media(conn, data_dir)
    of = find_orphan_frames(conn, data_dir)
    pr = find_prunable_restore_safety(data_dir)
    return {
        "db_bytes": db_bytes,
        "frames": {"bytes": _disk_bytes(frames_dir), "count": len(_dir_files(frames_dir)),
                   "orphan_count": len(of)},
        "media_cache": {"bytes": _disk_bytes(media_dir),
                        "count": len(_dir_files(media_dir)),
                        "orphan_count": len(om)},
        "restore_safety": {"bytes": sum(_size(f) for f in rs), "count": len(rs),
                           "prunable_count": len(pr), "keep": _KEEP_RESTORE_DEFAULT},
        "disk_free": free, "disk_total": total,
    }


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def prune_restore_safety(data_dir, keep: int = _KEEP_RESTORE_DEFAULT) -> list[str]:
    """Remove old restore-safety snapshots, keeping the newest ``keep``.

    Idempotent + path-escape safe. Returns the names removed.
    """
    data_dir = Path(data_dir)
    removed = []
    for f in find_prunable_restore_safety(data_dir, keep):
        if not _inside(f, data_dir):
            continue
        try:
            f.unlink()
            removed.append(f.name)
        except OSError as e:
            log.warning("prune_restore_safety: could not remove %s: %s", f.name, e)
    return removed


def purge_caches(conn, data_dir, *, frames: bool = False,
                 media_cache: bool = False, dry_run: bool = False) -> dict:
    """3.15.9 (owner: «кадры можно убирать в кэш, который потом при
    необходимости я смогу очистить»): wipe the WHOLE frames dir and/or the
    whole media cache — not just orphans.

    Safety: both dirs are pure caches — frames are re-derivable from the
    source video, media-cache files are re-downloadable; the database,
    session and user data are never touched. Path-escape safe (only the two
    known subdirectories are ever walked).
    """
    data_dir = Path(data_dir)
    out: dict = {"dry_run": dry_run, "removed": {}, "freed_bytes": {}}
    targets = []
    if frames:
        targets.append(("frames", data_dir / "frames"))
    if media_cache:
        targets.append(("media_cache", data_dir / "media-cache"))
    total = 0
    for name, directory in targets:
        removed, freed = [], 0
        if directory.is_dir():
            for f in sorted(directory.iterdir()):
                if not f.is_file() or not _inside(f, directory):
                    continue
                sz = _size(f)
                if not dry_run:
                    try:
                        f.unlink()
                    except OSError as e:
                        log.warning("purge_caches: could not remove %s: %s",
                                    f.name, e)
                        continue
                removed.append(f.name)
                freed += sz
                total += sz
        out["removed"][name] = sorted(removed)
        out["freed_bytes"][name] = freed
    out["removed_count"] = sum(len(v) for v in out["removed"].values())
    out["freed_total"] = total
    if not dry_run:
        out["report_after"] = storage_report(conn, data_dir)
    return out


def clean_storage(conn, data_dir, *, keep: int = _KEEP_RESTORE_DEFAULT,
                  dry_run: bool = False) -> dict:
    """Safe, idempotent cleanup of orphans + old restore-safety snapshots.

    Returns a report of what was (or, with ``dry_run``, would be) removed.
    Never touches retained files (see module docstring).
    """
    data_dir = Path(data_dir)
    om = find_orphan_media(conn, data_dir)
    of = find_orphan_frames(conn, data_dir)
    rs = find_prunable_restore_safety(data_dir, keep)
    removed_media, removed_frames, removed_rs = [], [], []

    def _unlink(f: Path) -> bool:
        if not f.is_file():
            return False
        try:
            f.unlink()
            return True
        except OSError as e:
            log.warning("clean_storage: could not remove %s: %s", f.name, e)
            return False

    for f in om:
        if not _inside(f, data_dir / "media-cache"):
            continue
        if dry_run or _unlink(f):
            removed_media.append(f.name)
    for f in of:
        if not _inside(f, data_dir / "frames"):
            continue
        if dry_run or _unlink(f):
            removed_frames.append(f.name)
    for f in rs:
        if not _inside(f, data_dir):
            continue
        if dry_run or _unlink(f):
            removed_rs.append(f.name)

    return {
        "dry_run": dry_run,
        "removed_media": sorted(removed_media),
        "removed_frames": sorted(removed_frames),
        "removed_restore_safety": sorted(removed_rs),
        "removed_count": len(removed_media) + len(removed_frames) + len(removed_rs),
        "report_after": None if dry_run else storage_report(conn, data_dir),
    }
