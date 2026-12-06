# mymp4 3.7.4 — Rollback Plan (GMKtec K12)

Because the deployment is **two-phase** (`DEPLOYMENT-3.7.4.md`), rollback is too.
Phase B (auth activation) is the cheap one — a two-line `.env` revert. Phase A (code +
schema) is a backup restore. Both are described with their **exact data consequences**.

## Phase B rollback — undo the auth activation (fast, no data loss)

**When:** after Stage 6–7 the Mini App is inaccessible to a legitimate user, the
password flow misbehaves, or you simply want to go back to the pre-auth behavior —
**without** undoing the code upgrade.

```bash
cd /home/adelf/projects/tg-video
# Revert the two lines (disable the profile; auth returns to the owner-only default):
sed -i 's/^AUTH_REQUIRED=1/AUTH_REQUIRED=0/; s/^AUTH_MULTI_USER=1/AUTH_MULTI_USER=0/' .env
grep -E '^AUTH_(REQUIRED|MULTI_USER)=' .env     # both now 0
systemctl restart tg-video.service
curl -fsS http://127.0.0.1:8080/healthz          # telegram_connected: true
```

**Data consequence:** **none.** Disabling the profile does not touch the `access` /
`access_attempts` rows or any post/queue data. The migrated schema (v8) stays in place
(3.7.4 code is fine on v8). You are simply back to "owner-only, no password gate."
Re-activating later is just re-setting the two lines to `1`.

> To **reset a stuck lockout or a forgotten password** without a full revert: the owner
> can call `POST /api/auth/set-password` (gated by owner identity — it works even while
> locked) to set a new password and clear the lockout. Use `POST /api/auth/revoke` to
> drop a single user's grant.

---

## Phase A rollback — restore the pre-upgrade code + database

**When to roll back (any of):** `tg-video.service` fails to start after the restart;
`/healthz` is not `telegram_connected: true` within ~60 s; the schema did not reach `8`;
source/queue/event/sent counts changed unexpectedly (should not — the migration is
additive); `PRAGMA foreign_key_check` is non-empty; the Mini App is broken.

### Honest data-preservation caveat (read this first)

The migration **v6 → v8 is additive** (new tables + `ADD COLUMN`); it does **not**
drop or rewrite existing rows, and `test_migration_upgrade.py` proves a
production-scale v6 DB round-trips row-for-row. **However**, if the app **ran** between
the upgrade and the rollback, it may have **created new data** (new `queue` items from
fresh Telegram events, new `posts`, new `sent` rows, a new `access` grant, etc.).

- The **pre-upgrade backup** (`pre-3.7.4-<TS>.db`, taken in Stage 1) contains the state
  **at backup time only** — it does **not** contain any data created after the upgrade.
- The **post-upgrade** DB (`data.db.post-upgrade.bak`, set aside below) **does** contain
  that new data, on the **v8** schema.

So a full restore to the pre-upgrade backup is **not guaranteed to be zero-loss** if the
app processed traffic during the window. The plan below therefore:
1. **Preserves** the post-upgrade DB (so the new data is never destroyed), and
2. Gives you the option to **re-forward** (re-migrate / re-apply) instead of a hard
   restore when that is safe.

### Procedure (preserve-first, then restore)

```bash
cd /home/adelf/projects/tg-video
systemctl stop tg-video.service

# 1) PRESERVE the migrated (post-upgrade) DB — never delete it:
mv data/data.db data/data.db.post-upgrade.v8.bak

# 2) Restore the pre-upgrade backup (v6) as the live DB:
cp pre-3.7.4-<TIMESTAMP>.db data/data.db
# 3) Remove stale WAL sidecars so the restored DB opens cleanly:
rm -f data/data.db-wal data/data.db-shm

# 4) Restore the previous code (the 3.5.8 commit) + deps:
git checkout 6a3ffb4                     # 3.5.8
.venv/bin/pip install -q -r requirements.txt

# 5) Start + verify:
systemctl start tg-video.service
curl -fsS http://127.0.0.1:8080/healthz   # telegram_connected: true
.venv/bin/python -c "import sqlite3;print('schema',sqlite3.connect('data/data.db').execute(\"select value from meta where key='schema_version'\").fetchone()[0])"  # 6
```

**Result:** the host is back on 3.5.8 + schema v6, exactly as before the upgrade. The
post-upgrade v8 DB is preserved in `data.db.post-upgrade.v8.bak` (inspect it; if any
post-upgrade records matter, they are there).

### Prefer a forward-fix over a hard rollback when possible

If the **code** is fine but a specific **3.7.4 behavior** is wrong, or the app is merely
mis-configured (Phase B), **fix forward** (a targeted patch + commit, or the Phase B
revert) rather than a full restore — that preserves all post-upgrade data by definition.
Use the full Phase A restore only when the service itself is unhealthy.

---

## What is guaranteed either way

- The **WAL-aware backup** is a consistent point-in-time snapshot (`integrity_check: ok`),
  proven by `test_migration_upgrade.py` and `test_wal_backup_374.py` (a post-backup write
  is provably absent from the snapshot; the snapshot's content is byte-equal and FK-clean).
- **No other service** is touched by any rollback step.
- **No `--force` / `reset --hard` / history rewrite** is used; `git checkout <commit>` is
  a branch/checkout move on a clean tree.
- The pre-upgrade backup file is **never moved off the host** before a rollback is
  confirmed.

## After any rollback

- Keep **both** DB files (pre-upgrade backup + post-upgrade `.bak`) until the root cause
  is understood and the next deployment is proven.
- Record the exact failure, the log tail, and which rollback path was used, so the next
  deployment's Stage 0 gate can address it.
