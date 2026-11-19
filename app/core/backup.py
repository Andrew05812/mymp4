"""Backup inspection and safe restore helpers for the runtime SQLite DB.

Reuses the existing on-disk backup mechanism (/home/adelf/bin/backup_tg_video_db.py
and /home/adelf/backups/tg-video) rather than creating a parallel one. Only
read-only inspection is exposed here; restore is an explicit, confirmed,
atomic operation performed by the operator.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

BACKUP_DIR = Path.home() / "backups" / "tg-video"


def _list_backups() -> list[dict]:
    if not BACKUP_DIR.is_dir():
        return []
    out = []
    for p in sorted(BACKUP_DIR.glob("*.db"), key=lambda x: x.stat().st_mtime,
                    reverse=True):
        out.append({"path": str(p), "size": p.stat().st_size,
                    "mtime": p.stat().st_mtime,
                    "name": p.name})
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
        "db_path": db_path,
        "disk": disk,
    }
