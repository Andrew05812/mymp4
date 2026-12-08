# tg-video — database backup (installation + operation)

tg-video keeps an automatic, WAL-safe daily backup of its SQLite database. The
mechanism is fully versioned here so it can be reproduced on a fresh server build:

| File | Purpose |
|---|---|
| `backup_tg_video_db.py` | The backup script (online WAL-aware copy + integrity check + atomic rename + 30-day retention). |
| `tg-video-backup.service` | Hardened oneshot that runs the script. |
| `tg-video-backup.timer` | Triggers the service daily at 03:15 (`Persistent`, 10 min jitter). |

## Why it is safe

- **Online + consistent.** Opens the live `data/data.db` **read-only** and uses
  SQLite's online `backup()` API, which produces a consistent snapshot even while
  the app is writing (WAL-aware). It never locks or blocks the running app.
- **Integrity-gated.** Runs `PRAGMA integrity_check` on the new copy; a non-`ok`
  result aborts (no corrupt file is kept).
- **Atomic.** Writes to a `.tmp`, then `os.replace()` into place — readers never
  see a partial file.
- **Hardened service.** `ProtectSystem=strict`, `ReadOnlyPaths=` the live data dir,
  `ReadWritePaths=` only the backup dir, `NoNewPrivileges`, `PrivateTmp`.
- **Bounded.** 30-day retention prunes old copies automatically (~30 files, ~10 MB).

## Install / reproduce on a server

```bash
# 1) the script
install -m 700 -o adelf -g adelf deploy/backup_tg_video_db.py /home/adelf/bin/backup_tg_video_db.py
# 2) the units
install -m 644 deploy/tg-video-backup.service /etc/systemd/system/tg-video-backup.service
install -m 644 deploy/tg-video-backup.timer    /etc/systemd/system/tg-video-backup.timer
systemctl daemon-reload
systemctl enable --now tg-video-backup.timer
# 3) verify
systemctl list-timers tg-video-backup.timer
journalctl -u tg-video-backup.service -n 5
ls -lat /home/adelf/backups/tg-video/ | head
```

## Restoring

The running app cannot swap its own open `data.db`, so a restore is a deliberate
operator action. `POST /api/backup/restore` validates a backup (integrity) and
returns the exact steps + a safety snapshot of the current DB:

```bash
systemctl stop tg-video.service
cp <chosen-backup>.sqlite3 /home/adelf/projects/tg-video/data/data.db
systemctl start tg-video.service
```

Rollback = copy the `restore-safety-*` snapshot the plan created back over `data.db`.

## Verified on production (3.8.0 cycle, read-only)

- `tg-video-backup.timer` active — daily 03:15, last run + next run both sane.
- 38 copies / ~13 MB present, newest dated the day of the check (daily cadence holds).
- Latest copy: `PRAGMA integrity_check` = `ok`, `schema_version` = 9 → restorable.
