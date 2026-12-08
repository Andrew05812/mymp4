#!/usr/bin/python3
"""tg-video SQLite database backup (versioned copy of /home/adelf/bin/backup_tg_video_db.py).

WAL-safe online backup: opens the live DB read-only and uses SQLite's online
backup API (consistent even while the app is writing), writes to a temp file,
runs an integrity check, then atomically renames into place. Applies a 30-day
retention and keeps everything 0600/0700.

This is the SAME script the tg-video-backup.service oneshot runs; it is kept in
the repo so the backup mechanism is reproducible on a server rebuild (the live
copy lives at /home/adelf/bin/backup_tg_video_db.py). See tg-video-backup.{service,timer}.
"""
import os
import sqlite3
import time
from pathlib import Path
from datetime import datetime

os.umask(0o077)

SOURCE = Path("/home/adelf/projects/tg-video/data/data.db")
BACKUP_DIR = Path("/home/adelf/backups/tg-video")
RETENTION_DAYS = 30


def main():
    if not SOURCE.is_file():
        raise RuntimeError(f"Database not found: {SOURCE}")

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUP_DIR, 0o700)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    final = BACKUP_DIR / f"tg-video-{stamp}.sqlite3"
    temp = BACKUP_DIR / f".tg-video-{stamp}.tmp"

    src = None
    dst = None

    try:
        src = sqlite3.connect(
            f"file:{SOURCE}?mode=ro", uri=True, timeout=30
        )
        dst = sqlite3.connect(temp, timeout=30)

        src.backup(dst, pages=256, sleep=0.1)

        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {result}")

        dst.close()
        dst = None
        src.close()
        src = None

        os.chmod(temp, 0o600)
        os.replace(temp, final)

        cutoff = time.time() - RETENTION_DAYS * 86400
        for item in BACKUP_DIR.glob("tg-video-*.sqlite3"):
            if item != final and item.stat().st_mtime < cutoff:
                item.unlink()

        print(f"Backup OK: {final}")
        print(f"Size: {final.stat().st_size} bytes")
        print("Integrity: ok")

    finally:
        if dst:
            dst.close()
        if src:
            src.close()
        if temp.exists():
            temp.unlink()


if __name__ == "__main__":
    main()
