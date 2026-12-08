# 3.7.6 — Production Deployment Report & Runbook (GMKtec K12)

> **STATUS: EXECUTED on 2026-12-07 (verified).** All gates passed. Production was
> brought to **3.7.6** (initially deployed at `931da51`), schema **v9**,
> `AUTH_REQUIRED=1` + `AUTH_MULTI_USER=1`, Telegram connected, FFmpeg installed, and
> the legacy `restore-safety-*` leak was pruned 80→5. Server access for that run was
> via the user's own key-based SSH over Tailscale
> (`adelf@100.116.158.118:2222`), because the `mcp__server-mysw__*` tool was
> unavailable that session.
>
> **⚠️ CURRENT PRODUCTION STATE (re-verified at the start of the 3.8.0 cycle):**
> the production code is **`87b62a0`** (== `origin/main` `a99c5cc` app code) — *not*
> `931da51`. After this 3.7.6 deploy, the **P2 SIGTERM fix** (`87b62a0`) was found in
> the post-deploy soak, committed, and **re-deployed** (see `final-report.md` +
> `87b62a0`). The **owner login-password bootstrap has since been completed**
> (read-only check confirms `settings.auth.password_hash` is **SET**; an allowed user
> was also added). So the two "outstanding" items in the original report are now both
> resolved. **The runbook in sections 1–7 below is the as-executed 3.7.6 procedure,
> kept for the record; the SHAs in it (`6a3ffb4`, `7bfade9`, `931da51`) are
> historical (state at that time) and are NOT the current production code.** Do not
> treat them as commands to re-run against the current system.
>
> **Execution results (2026-12-07):**
> - Backup: `/home/adelf/backups/tg-video-3.7.6-20261207-170208` — consistent online
>   backup, `integrity_check: ok`, v6, 7 sources / 583 queue; verified restorable.
> - FFmpeg: `6.1.1-3ubuntu5` installed (`EXIT=0`, dpkg consistent).
> - Phase A: code `931da51`, **v6→v9 migrated** on the live DB, data preserved
>   (7 sources; queue 583→600; events 1837→1890 — only grew, no loss),
>   `telegram_connected:true`, `GET /` → 200.
> - Phase B: `AUTH_REQUIRED=1` + `AUTH_MULTI_USER=1`; unauthenticated API requests
>   return **401**; owner password **not yet set (bootstrap pending)**.
> - §9 cleanup: `restore-safety-*` **80 → 5** files (9.4M → 600K) via the app's own
>   `prune_restore_safety` (symlink-safe); service stayed healthy.
> - Rollback artifacts in place: the backup dir + `.env.pre-auth` (config rollback).

## 0. What changed (3.5.8 → 3.7.6)

| Area | From | To |
|---|---|---|
| Code | `6a3ffb4` (3.5.8) | `7bfade9` (3.7.6) |
| DB schema | v6 | **v9** (auto-migrates on app start; additive + idempotent) |
| Auth | off | **Phase B**: `AUTH_REQUIRED=1`, `AUTH_MULTI_USER=1` |
| FFmpeg | absent | **installed** (frames / video_note) |
| Storage | unbounded `restore-safety-*` (71 files) | self-pruning (keep 5) + new diagnostics/cleanup UI |

Release notes for this jump are cumulative of 3.5.9→3.7.6; the tested unit is the
`7bfade9` tree (the 3.7.6 base code). **Note:** the code actually left running in
production is `87b62a0` — the 3.7.6 base plus the P2 SIGTERM handler fix that was
found in the post-deploy soak and re-deployed (see `final-report.md`). `7bfade9` and
`931da51` are historical 3.7.6 commits; `87b62a0` / `a99c5cc` are current. The v6→v9
migration was validated locally (migration tests + a fresh-DB startup) — it is
additive and safe on existing rows.

## 1. Pre-deploy re-check (READ-ONLY — do first, record results)

> *[Historical]* The `expect:` values below (schema **v6**, code **`6a3ffb4`**)
> were the pre-3.7.6 baseline captured at that time. They are NOT the current state
> (production is now schema v9 / code `87b62a0`).

```bash
cd /home/adelf/projects/tg-video
git rev-parse --abbrev-ref HEAD        # expect: main
git rev-parse --short HEAD             # expect: 6a3ffb4
git status --porcelain | wc -l         # expect: 0 (clean)
systemctl is-active tg-video.service   # expect: active
systemctl show tg-video -p NRestarts   # record
curl -fsS http://127.0.0.1:8080/healthz          # telegram_connected:true
.venv/bin/python -c "import sqlite3;print(sqlite3.connect('data/data.db').execute('PRAGMA user_version').fetchone()[0])"  # expect 6 via meta
sqlite3 data/data.db "SELECT value FROM meta WHERE key='schema_version'"  # expect 6
grep -E '^(AUTH_REQUIRED|AUTH_MULTI_USER)=' .env   # presence only; do NOT print other secrets
df -h /home/adelf | tail -1            # record free
ls -1 data/restore-safety-*.db 2>/dev/null | wc -l # record (baseline for cleanup)
```

**Gate:** service active, `telegram_connected:true`, clean tree, schema v6. If
anything differs, stop and reconcile before proceeding.

## 2. Backup (WAL-aware) + verified restore

Create a consistent backup **while the service is running** by using SQLite's
online backup API (it copies the WAL correctly — a plain `cp` of a live
`data.db` + `-wal` can be inconsistent). Save it outside the repo.

```bash
cd /home/adelf/projects/tg-video
TS=$(date +%Y%m%d-%H%M%S)
BK=/home/adelf/backups/tg-video-$TS
mkdir -p "$BK"
# 2a. Consistent DB backup (online, WAL-aware)
.venv/bin/python - "$BK/data.db" <<'PY'
import sys, sqlite3
src = sqlite3.connect('file:data/data.db?mode=ro', uri=True)
dst = sqlite3.connect(sys.argv[1])
with dst:
    src.backup(dst)
dst.close(); src.close()
print("db backup ok")
PY
# 2b. Copy the Telegram session (do NOT modify in place)
cp -p data/session.session "$BK/session.session"
# 2c. Snapshot the code + config for rollback
git rev-parse HEAD > "$BK/HEAD"
git archive HEAD | tar -x -C "$BK/code" 2>/dev/null || { mkdir -p "$BK/code"; git archive HEAD | tar -x -C "$BK/code"; }
cp -p .env "$BK/env.snapshot"          # for reference; contains secrets — keep perms 600
chmod 600 "$BK/env.snapshot"
# 2d. VERIFY the backup actually restores (proves it is usable, not just copied)
.venv/bin/python - "$BK/data.db" <<'PY'
import sys, sqlite3
c = sqlite3.connect(sys.argv[1])
print("restore-check schema_version:", c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
print("restore-check sources:", c.execute("SELECT count(*) FROM sources").fetchone()[0])
print("restore-check integrity:", c.execute("PRAGMA integrity_check").fetchone()[0])
PY
```

**Gate:** `restore-check integrity: ok`, `schema_version: 6`, `sources` count
matches live. Record `$BK` path — it is the rollback point. If the restore-check
fails, do **not** deploy; fix the backup first.

## 3. Install + verify FFmpeg

```bash
sudo apt-get update -y
sudo apt-get install -y ffmpeg
ffmpeg -version 2>&1 | head -1
ffprobe -version 2>&1 | head -1
```

**Gate:** both report a version. (No app dependency added in 3.7.6; FFmpeg is
only needed for video_note/frame thumbnails. The app degrades gracefully without
it, but install it as agreed.)

## 4. PHASE A — deploy code + migrate (auth stays OFF)

```bash
cd /home/adelf/projects/tg-video
git fetch origin
git status --porcelain           # must be clean; if dirty, stop and reconcile (never force)
git checkout 7bfade9             # [HISTORICAL] 3.7.6 deploy commit. Current production code is 87b62a0.
# No new Python dependencies in 3.7.6 (stdlib-only storage module). If
# requirements.txt changed across the jump, run: .venv/bin/pip install -r requirements.txt
sudo systemctl restart tg-video.service
sleep 5
systemctl is-active tg-video.service          # expect active
systemctl show tg-video -p NRestarts          # should not be climbing
journalctl -u tg-video.service -n 40 --no-pager | tail -40   # look for migration/startup errors
curl -fsS http://127.0.0.1:8080/healthz       # telegram_connected:true
sqlite3 data/data.db "SELECT value FROM meta WHERE key='schema_version'"   # expect 9
# Spot-check the DB survived migration
sqlite3 data/data.db "SELECT (SELECT count(*) FROM sources), (SELECT count(*) FROM queue), (SELECT count(*) FROM posts)"
curl -sS -o /dev/null -w "open / -> %{http_code}\n" http://127.0.0.1:8080/
```

**Gate (Phase A):** service active, `telegram_connected:true`, schema v9, source
/queue counts unchanged from step 1, `/` returns 200, app still openable with
auth off. If it fails: **rollback** (section 6).

## 5. PHASE B — enable auth (owner bootstraps in UI)

Set the two auth switches **in `.env`** (do not print secrets):

```bash
cd /home/adelf/projects/tg-video
cp -p .env .env.pre-auth            # in-place rollback of just the config
if grep -q '^AUTH_REQUIRED=' .env; then sed -ri 's/^AUTH_REQUIRED=.*/AUTH_REQUIRED=1/' .env; else printf 'AUTH_REQUIRED=1\n' >> .env; fi
if grep -q '^AUTH_MULTI_USER=' .env; then sed -ri 's/^AUTH_MULTI_USER=.*/AUTH_MULTI_USER=1/' .env; else printf 'AUTH_MULTI_USER=1\n' >> .env; fi
grep -E '^AUTH_(REQUIRED|MULTI_USER)=' .env     # expect both = 1
sudo systemctl restart tg-video.service
sleep 5
systemctl is-active tg-video.service
curl -fsS http://127.0.0.1:8080/healthz        # telegram_connected:true
curl -sS -o /dev/null -w "open / (unauth) -> %{http_code}\n" http://127.0.0.1:8080/
```

**Owner bootstrap (in the browser):** open the Mini App URL
(`https://tg-video-proxy.andrey05812andrey05812.workers.dev/`). With
`AUTH_REQUIRED=1` and no owner password set, the **owner** (the Telegram account
whose `id == OWNER_ID`) is presented a bootstrap screen to set a password and
unlocks. Then authorize any other users from the **Доступ** tab.

**Gate (Phase B):** owner can bootstrap + log in; a non-owner is locked out with
no password; `telegram_connected:true`. If the owner is accidentally locked out,
restore `.env.pre-auth` + restart (auth back off) + retry.

## 6. Rollback (use only if a gate fails)

Two independent rollback axes — **code** and **data**:

- **Phase B only (auth misbehaviour):** `cp .env.pre-auth .env && sudo systemctl restart tg-video.service`.
- **Phase A (bad code / migration):**
  1. `cp -p data/data.db* /tmp/failed-v9/` (preserve the migrated DB for forensics).
  2. Restore the pre-deploy DB from the backup: `cp "$BK/data.db" data/data.db` and remove stale `data.db-wal`/`-shm` only if the restored DB has none (SQLite rebuilds the WAL).
  3. `git checkout 6a3ffb4 && .venv/bin/pip install -r requirements.txt` (if deps changed).
  4. `sudo systemctl restart tg-video.service` + verify health.
- **Code is on GitHub:** the current commit is saved in `$BK/HEAD`; nothing is
  force-pushed or history-rewritten. Rollback is `git checkout <old-commit>`, never `reset --hard --keep`/`push --force`.

**Caution — new data after upgrade:** if the app ran on v9 and captured new
posts/queue rows before a rollback, a straight restore of the v6 backup would
lose that new data. Preserve the v9 DB first (step 1 above) and reconcile the
small delta; prefer resolving the problem forward over a destructive rollback.

## 7. Post-deploy verification (final)

```bash
systemctl is-active tg-video.service
systemctl show tg-video -p NRestarts
curl -fsS http://127.0.0.1:8080/healthz
sqlite3 data/data.db "SELECT value FROM meta WHERE key='schema_version'"
ffmpeg -version 2>&1 | head -1
# Storage: the new diagnostics report + one orphan cleanup cycle is safe & idempotent
# (owner-only). Verify restore-safety count is now bounded (<= 5).
ls -1 data/restore-safety-*.db 2>/dev/null | wc -l
# Public Mini App still resolves through the CF worker -> Tailscale funnel:
curl -sS -o /dev/null -w "%{http_code}\n" https://tg-video-proxy.andrey05812andrey05812.workers.dev/
```

Record: service state, restarts, health, schema version, auth mode, FFmpeg,
restore-safety count, public URL status.
