"""Backup inspection and safe restore helpers for the runtime SQLite DB.

Reuses the existing on-disk backup mechanism (/home/adelf/bin/backup_tg_video_db.py
and /home/adelf/backups/tg-video) rather than creating a parallel one. Only
read-only inspection is exposed here; restore is an explicit, confirmed,
atomic operation performed by the operator.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

from config import DATA_DIR

BACKUP_DIR = Path.home() / "backups" / "tg-video"


def _list_backups() -> list[dict]:
    """List valid backup files (*.db or *.sqlite3), newest first.

    Excludes SQLite WAL sidecars (they end in -wal/-shm and are not matched).
    """
    if not BACKUP_DIR.is_dir():
        return []
    out = []
    for pattern in ("*.sqlite3", "*.db"):
        for p in BACKUP_DIR.glob(pattern):
            out.append({"path": str(p), "size": p.stat().st_size,
                        "mtime": p.stat().st_mtime, "name": p.name})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def _integrity(path) -> str:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:
        return f"error: {exc}"


def backup_info(database) -> dict:
    backups = _list_backups()[:20]
    latest = backups[0] if backups else None
    db_path = None
    for row in (database.conn.execute(
            "PRAGMA database_list").fetchall()):
        if row[1] == "main":
            db_path = row[2]
    disk = None
    try:
        st = os.statvfs(str(BACKUP_DIR) if BACKUP_DIR.is_dir() else "/")
        disk = {"free": st.f_bavail * st.f_frsize, "total": st.f_blocks * st.f_frsize}
    except Exception:
        pass
    return {
        "backup_dir": str(BACKUP_DIR),
        "count": len(backups),
        "latest": latest,
        "last_integrity": _integrity(latest["path"]) if latest else None,
        # Full list so the Mini App can offer restoring a specific copy (C3).
        "backups": backups,
        "db_path": db_path,
        "disk": disk,
    }

def _live_db_path(database) -> str:
    """Return the path of the live data.db."""
    try:
        for row in database.conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return row[2]
    except Exception:
        pass
    return str(Path(__file__).resolve().parent.parent / "data" / "data.db")


BACKUP_SCRIPT = Path.home() / "bin" / "backup_tg_video_db.py"


def create_backup() -> dict:
    """Run the existing backup script (same one the systemd timer calls)."""
    import subprocess
    if not BACKUP_SCRIPT.is_file():
        return {"ok": False, "error": f"script not found: {BACKUP_SCRIPT}"}
    try:
        r = subprocess.run([sys.executable, str(BACKUP_SCRIPT)],
                           capture_output=True, text=True, timeout=300)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": r.returncode == 0, "returncode": r.returncode,
            "stdout": r.stdout[-500:], "stderr": r.stderr[-500:]}


def restore_plan(database, backup_path: str) -> dict:
    """Validate a backup and produce an atomic restore plan.

    The running app cannot safely swap its own open data.db, so this prepares
    everything and returns the exact operator commands. It also snapshots the
    current DB as a safety net.
    """
    from pathlib import Path as _P
    p = _P(backup_path)
    if not p.is_file():
        return {"ok": False, "error": "backup not found"}
    integ = _integrity(str(p))
    if integ != "ok":
        return {"ok": False, "error": f"backup failed integrity: {integ}"}
    # safety snapshot of the current DB (config.DATA_DIR / data.db)
    import datetime
    import sqlite3
    safety = None
    try:
        db_path = _live_db_path(database)
        d = DATA_DIR / ('restore-safety-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '.db')
        cur = sqlite3.connect(db_path)
        b = sqlite3.connect(str(d))
        cur.backup(b); b.close(); cur.close()
        safety = str(d)
        # Keep restore-safety snapshots bounded (3.7.6 §9): prune all but the
        # newest few so a long-lived server does not accumulate them forever.
        try:
            from app.core import storage as _storage
            _storage.prune_restore_safety(DATA_DIR)
        except Exception:  # pruning is best-effort; never fail the restore plan
            pass
    except Exception as exc:
        return {"ok": False, "error": f"safety backup failed: {exc}"}
    return {
        "ok": True,
        "backup": backup_path,
        "integrity": integ,
        "safety_backup": safety,
        "steps": [
            "systemctl stop tg-video.service",
            f"cp {backup_path} {DATA_DIR / 'data.db'}",
            "systemctl start tg-video.service",
        ],
        "rollback": f"cp {safety} {DATA_DIR / 'data.db'}",
        "warning": "restore replaces the live database; only proceed after confirmation",
    }
