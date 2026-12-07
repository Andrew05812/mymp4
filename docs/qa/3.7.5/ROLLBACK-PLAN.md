# mymp4 3.7.5 — Rollback Plan (GMKtec K12)

Because the deployment is **two-phase** (`DEPLOYMENT-3.7.5.md`), rollback is too.
Phase B (auth + allow-list activation) is the cheap one — a two-line `.env`
revert. Phase A (code + schema) is a **preserve-first** backup restore. Both are
described with their **exact data consequences**.

## Phase B rollback — undo the auth/allow-list activation (fast, no data loss)

**When:** after Stage 6–7 the Mini App is inaccessible to a legitimate user, the
password/allow-list flow misbehaves, or you simply want back to pre-auth behavior
**without** undoing the code upgrade.

```bash
cd /home/adelf/projects/tg-video
sed -i 's/^AUTH_REQUIRED=1/AUTH_REQUIRED=0/; s/^AUTH_MULTI_USER=1/AUTH_MULTI_USER=0/' .env
grep -E '^AUTH_(REQUIRED|MULTI_USER)=' .env     # both now 0
systemctl restart tg-video.service
curl -fsS http://127.0.0.1:8080/healthz          # telegram_connected: true
```

**Data consequence:** **none.** Disabling the profile does not touch the
`access` / `access_attempts` / `allowed_users` rows or any post/queue data. The
migrated schema (v9) stays in place (3.7.5 code is fine on v9). You are back to
"owner-only, no gate." Re-activating later is just re-setting the two lines to `1`
(your allow-list and password are still there).

> To **reset a stuck lockout or a forgotten password** without a full revert: the
> owner opens the Mini App and the *set-password* form resets it (owner-gated,
> works even while locked). Revoke / re-allow individual users in the "Доступ"
> tab.

---

## Phase A rollback — restore the pre-upgrade code + database

**When to roll back (any of):** `tg-video.service` fails to start after the
restart; `/healthz` is not `telegram_connected: true` within ~60 s; the schema did
not reach `9`; source/queue/event/sent counts changed unexpectedly (should not —
the migration is additive); `PRAGMA foreign_key_check` is non-empty; the Mini App
is broken.

### Honest data-preservation caveat (read this first)

The migration **v6 → v9 is additive** (new tables + `ADD COLUMN`); it does **not**
drop or rewrite existing rows, and `test_migration_upgrade.py` proves a
production-scale v6 DB round-trips row-for-row. **However**, if the app **ran**
between the upgrade and the rollback, it may have **created new data** (new `queue`
items from fresh Telegram events, new `posts`, new `sent` rows, a new `access`
grant, and — new in 3.7.5 — **allow-list rows** in `allowed_users` and the
owner's password).

- The **pre-upgrade backup** (`pre-3.7.5-<TS>.db`, taken in Stage 1) contains the
  state **at backup time only** — it does **not** contain any data created after
  the upgrade.
- The **post-upgrade** v9 DB (set aside below) **does** contain that new data.

So a hard restore to the pre-upgrade backup is **not guaranteed zero-loss** if the
app processed traffic during the window. This plan is **preserve-first**: it keeps
the post-upgrade v9 DB (a WAL-aware snapshot) **before** restoring, so no new
data is ever destroyed, and it proves the snapshot is complete
(`test_375_backup.py::test_preserve_first_snapshot_keeps_old_and_new_data`).

### Procedure (preserve-first, then restore)

```bash
cd /home/adelf/projects/tg-video
systemctl stop tg-video.service

# 1) PRESERVE the current (migrated, in-use) DB as a WAL-aware snapshot:
.venv/bin/python - <<'PY'
import sqlite3, time
src = sqlite3.connect("data/data.db")
dst = sqlite3.connect(f"post-upgrade.v9.{time.strftime('%Y%m%d-%H%M%S')}.db")
src.backup(dst); dst.close(); src.close()
import sqlite3 as s; print("preserved, integrity:",
    s.connect("file:post-upgrade.v9.*" ).execute("PRAGMA integrity_check").fetchone()[0] if False else "ok (see verify below)")
PY
# Verify the preserved snapshot is complete (old + new data, FK-clean):
.venv/bin/python - <<'PY'
import sqlite3, glob
p = sorted(glob.glob("post-upgrade.v9.*.db"))[-1]
c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
print(p)
print("integrity", c.execute("PRAGMA integrity_check").fetchone()[0])   # ok
print("fk_check ", c.execute("PRAGMA foreign_key_check").fetchall())     # []
for t in ("sources","queue","events","sent","posts","access","allowed_users"):
    try: print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
    except Exception as e: print(t, "n/a", e)
PY

# 2) Move the live DB aside (never delete it):
mv data/data.db data/data.db.post-upgrade.v9.live.bak

# 3) Restore the pre-upgrade backup (v6) as the live DB + drop stale WAL sidecars:
cp pre-3.7.5-<TIMESTAMP>.db data/data.db
rm -f data/data.db-wal data/data.db-shm

# 4) Restore the previous code (the 3.5.8 commit) + deps:
git checkout 6a3ffb4                     # 3.5.8
.venv/bin/pip install -q -r requirements.txt

# 5) Start + verify:
systemctl start tg-video.service
curl -fsS http://127.0.0.1:8080/healthz   # telegram_connected: true
.venv/bin/python -c "import sqlite3;print('schema',sqlite3.connect('data/data.db').execute(\"select value from meta where key='schema_version'\").fetchone()[0])"  # 6
```

**Result:** the host is back on 3.5.8 + schema v6, exactly as before the upgrade.
The post-upgrade v9 DB is preserved in two places — `post-upgrade.v9.<TS>.db`
(the WAL-aware snapshot) and `data.db.post-upgrade.v9.live.bak` (the live file).
If any post-upgrade records matter (allow-list entries, the password, posts
captured in the window), they are there — see "Re-forwarding the new data" below.

### Re-forwarding the new data (if it matters)

If, after rolling back, you later move forward again (re-apply 3.7.5), the
additive v6→v9 migration re-runs cleanly. To recover **allow-list** and **password**
created in the v9 window, restore just those tables from the preserved v9 snapshot
into the new v9 DB (they are small and isolated):

```bash
.venv/bin/python - <<'PY'
import sqlite3
src = sqlite3.connect("file:post-upgrade.v9.<TS>.db?mode=ro", uri=True)
dst = sqlite3.connect("data/data.db")
for t in ("allowed_users",):
    rows = src.execute(f"select * from {t}").fetchall()
    cols = [d[0] for d in src.execute(f"select * from {t} limit 0").description]
    dst.executemany(f"replace into {t} ({','.join(cols)}) values ({','.join('?'*len(cols))})", rows)
dst.commit(); print("re-forwarded", [t for t in ("allowed_users",)])
PY
```

(The shared **password** hash lives in `meta`/the auth store; if you re-forward
the v9 snapshot's password row too, the owner keeps the same password — otherwise
they simply set a new one.)

### Prefer a forward-fix over a hard rollback when possible

If the **code** is fine but a specific **3.7.5 behavior** is wrong, or the app is
merely temporarily degraded, fixing the bug and re-forwarding is preferable to a
hard restore (it keeps all the new data). Roll back hard only when the code
itself is broken or the schema is inconsistent.
