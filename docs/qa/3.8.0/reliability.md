# 3.8.0 — Reliability, Backup, Monitoring & Recovery

Direction 4. **Headline: the reliability architecture built across 3.7.x is sound
and well-tested. This cycle verified each pillar, closed one reproducibility gap
(the backup mechanism was on the server but not versioned in the repo), and added a
concrete §7.3 improvement — an explicit worker-stall signal so a live process with a
wedged worker no longer looks like "everything is fine."**

## Verdict

| Pillar | State | Evidence |
|---|---|---|
| SQLite concurrency | Sound + tested | single connection + global `RLock` + WAL + `timeout=30`; atomicity tested under threads |
| Crash recovery | Sound + tested | startup `recover()` reclaims in-flight tasks; delivery_unknown never blindly retried |
| Worker liveness (§7.3) | **Improved this cycle** | new `stale_inflight` signal (API + UI + tests) |
| Monitoring honesty | Sound + tested | per-source status from real events, not a blanket "ok" |
| Backup | Sound + **now versioned** | daily WAL-safe, integrity-gated, atomic, 30-day retention; verified on prod |
| Storage cleanup | Sound + tested | 3.7.6 orphan-only cleanup; `pos` convention verified against real data |

## SQLite concurrency

- **One** `sqlite3.connect(..., check_same_thread=False, timeout=30)` (the `timeout=30`
  is a 30 s busy-timeout, a safety net so a writer never fails with "database is
  locked" under brief contention).
- **WAL mode** (`PRAGMA journal_mode=WAL`): concurrent readers + a single writer, the
  right choice for a 24/7 single-node app.
- **All DB access is serialized through a global `threading.RLock`** (`db_lock`): the
  API endpoints use `@locked` / `dependencies`, and the ops handlers run their SQL
  inside the lock. The lock is a *threading* lock held only across the synchronous
  DB call (never across an `await`), so it cannot wedge the event loop.
- **Tests:** `test_concurrent_wrong_attempts_are_atomic` (a `ThreadPoolExecutor`
  hammers the lockout counter — the read-modify-write is serialized, no lost
  updates) and `test_media_cache_concurrent_single_download` (one download per file,
  no partial-write race).

## Crash recovery

On startup the queue calls `recover()` (app.py):
- **PROCESSING** (crashed before sending) → **PENDING** (retried).
- **SENDING** (crashed mid-send) → **`delivery_unknown`** — deliberately *not*
  blindly re-sent, because the send may already have landed (re-sending would
  duplicate). It is verified/retried explicitly instead.
- **RETRY** (backing off) → retried when due.

Tests: `test_recover_reclaims_stuck_processing`, `test_recover_sending_to_delivery_unknown`,
`test_verify_and_retry_delivery_unknown`. A worker-loop exception is caught, logged,
and the loop continues (the worker does not die on a transient error); a *process*
crash is handled by `systemctl restart` (tracked by `NRestarts`).

## Worker liveness (§7.3) — the §7.3 improvement

`/healthz` is correctly a **liveness probe** (process up + `telegram_connected`); it
never claims "everything works" — detailed status lives in `/api/monitoring`. The one
gap: a process can stay *up* while its worker loop is wedged (e.g. a hung batch), and
nothing explicitly flagged that. Fixed:

- **`Queue.stale_inflight()`** counts in-flight (processing/sending) tasks **past
  their lease** (`lease_until < now`). A task past its lease without having
  completed/failed means the worker made no progress on it — the exact "stalled
  pipeline" condition §7.3 calls out.
- **`/api/monitoring`** now returns a `worker` section: `stale_inflight`
  (`{processing, sending, total}`) + `making_progress` (false when `total > 0`).
- **UI:** the monitor shows a red banner "Очередь не продвигается: N задачи в
  обработке без прогресса (лизинг истёк)" when `stale_inflight.total > 0`, and stays
  quiet when healthy.
- **Tests:** `test_stale_inflight_flags_lease_expired_processing` (fresh lease not
  flagged; expired lease flagged; completing or `recover()` clears it) + a monitor
  render test (banner shown when stalled, absent when healthy).

## Monitoring honesty

`/api/monitoring` derives per-source status from **real events** (`source_health`):
`active` (recent activity + no recent error), `paused`, `archived`, `access_lost`,
`error` (recent error), `quiet` (old activity only), `unknown` (no events). There is
no blanket "ok" — a stalled or erroring source shows its real state. `telegram_connected`
reflects the **primary client's** actual connection (verified against production in
direction 2 — it is not fooled by the account table). Tests: the 7 tests in
`tests/test_monitoring.py`.

## Backup — audited + now versioned in the repo

The production backup is automatic, daily, and well-built. Audited read-only:

- **`tg-video-backup.timer`** — daily 03:15, `Persistent=true` (catches up if the box
  was off), 10 min jitter. Last run + next run both sane at check time.
- **`tg-video-backup.service`** — hardened oneshot (`ProtectSystem=strict`,
  `ReadOnlyPaths=` the live data dir, `ReadWritePaths=` only the backup dir,
  `NoNewPrivileges`, `PrivateTmp`).
- **The script** — opens the live DB **read-only** and uses SQLite's **online
  `backup()` API** (consistent while the app is writing, WAL-aware, never blocks the
  app); writes to a temp file, runs `PRAGMA integrity_check` (aborts on non-`ok`),
  `os.replace` into place (atomic), `0600`/`0700` perms, **30-day retention**.
- **Result on prod:** 38 copies / ~13 MB, newest dated the day of the check (daily
  cadence holds); latest copy `integrity_check = ok`, `schema_version = 9` →
  restorable.

**Gap closed this cycle:** the script + the two units lived only on the server
(`/home/adelf/bin/`, `/etc/systemd/system/`) and were **not in the repo** — so a
fresh build had no way to reproduce the backup. They are now versioned:
`deploy/backup_tg_video_db.py`, `deploy/tg-video-backup.service`,
`deploy/tg-video-backup.timer`, with `deploy/backup.md` (install/restore steps). The
running backup was **not touched** (it already works); this only makes it reproducible.

**Restore** remains a deliberate operator action: `POST /api/backup/restore`
validates a backup (integrity) + snapshots the current DB as a safety net + returns
the exact stop/copy/start steps and the rollback command (the running app cannot
swap its own open `data.db`).

## Storage cleanup

3.7.6's orphan-only cleanup was verified consistent with the real data model:
`media_cache_name(post_id, pos, ...)` uses the **exact** `(post_id, pos)` from
`post_items`, and real albums confirm **1-based `pos`**, so a cache file is removable
only if its `(post_id, pos)` maps to no live `post_items` row. No change needed.
Covered by `tests/test_storage_cleanup.py`.

## Reliability test coverage (summary)

- Concurrency: atomic lockout under threads; media-cache single download.
- Crash recovery: reclaim processing; sending → delivery_unknown; verify/retry unknown.
- Worker liveness: stale_inflight (this cycle) — fresh/expired/completed/recovered.
- Monitoring: all 7 status states; queue + sources + worker in the endpoint.
- WAL backup: `tests/test_wal_backup_374.py`.
- Full regression: the whole suite is green (318 pass + 1 POSIX-only skip on Windows).

## Known limitations (honest)

1. **Recovery is on-restart.** A task wedged in a hung batch (no process crash) is
   recovered on the next service start by `recover()`; the new `stale_inflight`
   signal now makes that wait *visible* rather than hidden, but it does not
   auto-reclaim mid-run. Telethon timeouts make a true hang unlikely, so this is
   acceptable; a mid-run periodic reclaim is a possible follow-up (it must preserve
   the `delivery_unknown` no-double-send semantics).
2. **Backup files carry empty WAL sidecars** (`-wal` 0 B, `-shm`). Harmless (the copy
   is integrity-checked `ok` and a 0-byte WAL holds no pending data, so copying the
   `.sqlite3` alone restores correctly), noted for completeness.
