# mymp4 3.7.3 — Production Release Plan & Checklist (GMKtec K12)

**Upgrade under way:** 3.5.8 → **3.7.3** (a 3-version jump).
**Current production state (verified read-only before this iteration):**

| Item | Value |
|---|---|
| Repo on server | `/home/adelf/projects/tg-video` (commit `6a3ffb4` = 3.5.8) |
| systemd service | `tg-video.service` (active, 0 restarts) |
| SQLite | `data/data.db`, **schema v6** (will auto-migrate to **v8** on start) |
| Telethon | 1.45.0 (matches `requirements.txt` — **no change needed**) |
| Python | 3.12.3 |
| **FFmpeg** | **NOT INSTALLED** ← the one new prerequisite |
| `.env` | has all required keys; 3.7.x vars absent (all optional → defaults) |

**What changes on disk:** new code + a **two-step additive schema migration**
(v6→v7: content layer `posts`/`post_items`/`accounts`; v7→v8: `access` table +
`account_id` columns). Both are `CREATE TABLE IF NOT EXISTS` / `ADD COLUMN` —
**no data is dropped or rewritten.** The migration + data-preservation path is proven
by `tests/test_migration_upgrade.py` at production scale.

> **Golden rule:** take a **WAL-aware backup before touching anything**, and do not
> proceed until it passes `integrity_check`. That backup is the rollback safety net.

---

## Stage 0 — Pre-deploy on the DEV machine / CI (NOT on GMKtec)

Run the full gate and confirm it is green **before** going to the server:

```bash
.venv/bin/python -m pytest tests/ -q            # expect: 256 passed
.venv/bin/python -m ruff check app/             # expect: clean
# Linux/production-stack check (optional but recommended):
#   docker build -f deploy/qa/Dockerfile.base -t mp4linux-base .
#   docker run --rm -v "$PWD:/app" mp4linux-base bash /app/deploy/qa/linux_compat.sh
#   expect: 12 passed, 0 failed
```

**Gate:** do not continue until `256 passed` + `ruff clean`.
**Confirm the release commit** is pushed to `origin/main` and note its short hash.

---

## Stage 1 — On GMKtec: read-only pre-flight + backup (safety net)

```bash
# 1. Confirm we are on the right host + current commit
cd /home/adelf/projects/tg-video
hostname                                # mysw
git rev-parse --short HEAD              # expect 6a3ffb4 (3.5.8) BEFORE upgrade
git status --short                      # expect: clean (no unexpected local edits)

# 2. Confirm service health + current Telegram connection
systemctl is-active tg-video.service     # active
curl -fsS http://127.0.0.1:8080/healthz  # {"status":"ok","telegram_connected":true}

# 3. Confirm current schema + real data counts (record them to compare after)
.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect("data/data.db")
print("schema", c.execute("select value from meta where key='schema_version'").fetchone()[0])
for t in ("sources","queue","events","sent"):
    print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
PY

# 4. WAL-aware BACKUP (the online SQLite backup API — NOT a `cp` of a live DB).
#    This is the rollback safety net.
.venv/bin/python - <<'PY'
import sqlite3, time
src = sqlite3.connect("data/data.db")
dst = sqlite3.connect(f"pre-3.7.3-{time.strftime('%Y%m%d-%H%M%S')}.db")
src.backup(dst); dst.close(); src.close()
print("backup written")
PY
#    Verify the backup is valid before proceeding:
.venv/bin/python - <<'PY'
import sqlite3, glob
p = sorted(glob.glob("pre-3.7.3-*.db"))[-1]
c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
print(p, "integrity:", c.execute("PRAGMA integrity_check").fetchone()[0])
c.execute("select count(*) from queue").fetchone()
PY
```

**Gate:** the backup file exists **and** its `integrity_check` is `ok`. Record the
backup filename — it is the rollback target. Do **not** move it off the host (it is
the local rollback source).

---

## Stage 2 — Install FFmpeg (the one new prerequisite)

```bash
sudo apt-get update
sudo apt-get install -y ffmpeg
# Verify:
command -v ffmpeg && ffmpeg -version | head -1   # ffmpeg 6.x
command -v ffprobe                               # present
```

> If FFmpeg cannot be installed (e.g. no network), the upgrade still works — the
> app runs and degrades gracefully (frame generation unavailable). Install FFmpeg
> whenever possible to enable the random-frame feature. This is **not** a blocker
> for the code upgrade, only for that one feature.

---

## Stage 3 — Deploy the new code

```bash
cd /home/adelf/projects/tg-video
git fetch origin
git rev-parse HEAD                    # current
git pull --ff-only origin main        # fast-forward to the 3.7.3 commit (no force, no rewrite)
git rev-parse --short HEAD            # confirm it now matches the release commit from Stage 0

# Dependencies: requirements.txt is unchanged in a way that needs action, but
# run it to be safe (Telethon stays pinned at 1.45.0 — verify, don't upgrade it):
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -c "import telethon; print('telethon', telethon.__version__)"  # expect 1.45.0
```

**Gate:** `git pull --ff-only` succeeds (if it is refused due to local changes,
STOP and investigate — do not force, do not `reset --hard`). Telethon is still 1.45.0.

---

## Stage 4 — Restart (this triggers the v6→v8 migration)

```bash
systemctl restart tg-video.service
# The app migrates the DB on startup (v6 -> v7 -> v8), all additive.
```

---

## Stage 5 — Post-deploy verification (read-only)

```bash
systemctl is-active tg-video.service     # active
systemctl status tg-video.service --no-pager -n 30   # look for the startup log; no tracebacks

# Health + Telegram connection:
curl -fsS http://127.0.0.1:8080/healthz
#   expect: {"status":"ok","telegram_connected":true}

# Migration landed + data preserved (compare counts against Stage 1):
.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect("data/data.db")
print("schema", c.execute("select value from meta where key='schema_version'").fetchone()[0])  # expect 8
for t in ("sources","queue","events","sent"):
    print(t, c.execute(f"select count(*) from {t}").fetchone()[0])  # same counts as Stage 1
PY

# New tables exist (content layer + access):
.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect("data/data.db")
t = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
print(sorted(x for x in t if x in {"posts","post_items","accounts","access"}))
PY

# The Mini App still loads through the public proxy:
#   https://tg-video-proxy.andrey05812andrey05812.workers.dev/   (opens, shows "mymp4")
```

**Pass criteria (ALL must be true):**
- `tg-video.service` active, no tracebacks in the last 30 log lines.
- `/healthz` → `telegram_connected: true`.
- **schema is `8`** and **source/queue/event/sent counts are unchanged** from Stage 1.
- `posts`, `post_items`, `accounts`, `access` tables present.
- Mini App loads through the public URL and shows the **mymp4** branding.

---

## Rollback plan

**When to roll back** (any of): service fails to start after restart; `/healthz`
not `telegram_connected: true` within ~60s; schema did not reach `8`; data counts
changed unexpectedly; Mini App broken.

**Because the migration is additive and a WAL backup exists, rollback is a backup
restore — no data loss:**

```bash
systemctl stop tg-video.service
# Point data.db back at the pre-upgrade backup (keep the post-upgrade DB aside first):
mv data/data.db data/data.db.post-upgrade.bak
cp pre-3.7.3-<TIMESTAMP>.db data/data.db        # the Stage 1 backup
# (WAL sidecars belong to the new DB; remove stale ones so the restored DB is clean:)
rm -f data/data.db-wal data/data.db-shm
# Restore the previous code:
cd /home/adelf/projects/tg-video
git checkout <OLD_COMMIT>            # 6a3ffb4 (3.5.8)
.venv/bin/pip install -q -r requirements.txt
systemctl start tg-video.service
curl -fsS http://127.0.0.1:8080/healthz     # confirm recovered
```

> If the **new** code is fine but a specific 3.7.3 *feature* misbehaves, prefer a
> targeted fix + forward commit over a full rollback. Only roll the whole release if
> the service itself is unhealthy. The `data.db.post-upgrade.bak` lets you re-inspect
> the migrated DB if needed.

---

## Post-deploy: watch for 24–48h

- `journalctl -u tg-video.service -f` for the first hour (startup + first deliveries).
- Confirm new posts land in `sent` / `posts` and the Mini App shows real content.
- Frame generation: send a video post and confirm a frame appears (FFmpeg path).
- Any lockout / access event: check `access_attempts` (new in v8).

---

## Explicit non-goals / do-NOT-do in this deploy

- Do **not** touch any other service (`mybot`, RailwayWizzard/Postgres, Samba,
  Uptime Kuma, Tailscale, `cloudflared.service`, Flowseal `tg-ws-proxy`).
- Do **not** change `.env` (all new vars are optional). Do **not** change Telethon
  (stay on 1.45.0). Do **not** `git push --force` / `reset --hard` / rewrite history.
- Do **not** restart the whole server. Operate only on `tg-video.service`.
- Never log or copy `.env`, `data/session.session`, or DB contents into this repo.
