# mymp4 3.7.5 — Production Deployment Plan (GMKtec K12)

**Upgrade:** 3.5.8 → **3.7.5** (a 3-version jump; schema **v6 → v9**, additive).
**Two-phase:** **Phase A** upgrades the code + migrates the schema (low-risk,
reversible, auth still off); **Phase B** activates the hardened release profile
`AUTH_REQUIRED=1 + AUTH_MULTI_USER=1` and switches on the **allow-list access
model** (a behavior change, independently reversible). Each phase has its own
gate, so a problem in B never forces undoing A.

**Current production state (verified read-only before this iteration):**

| Item | Value |
|---|---|
| Repo on server | `/home/adelf/projects/tg-video` (commit `6a3ffb4` = 3.5.8) |
| systemd service | `tg-video.service` (active, `telegram_connected: true`) |
| SQLite | `data/data.db`, **schema v6** (→ **v9** on first 3.7.5 start) |
| Data scale | sources 7, queue 562, events 1774, sent 519 |
| Telethon | 1.45.0 (matches `requirements.txt` — **no change needed**) |
| Python | 3.12.3 |
| FFmpeg | **NOT INSTALLED** (prerequisite for thumbnails only; app degrades gracefully) |
| `.env` | has the required keys; `AUTH_REQUIRED`/`AUTH_MULTI_USER` absent (auth **off**) |

> **Golden rule:** take a **WAL-aware backup before touching anything** and do not
> proceed until it passes `integrity_check`. That backup is the rollback safety
> net for **both** phases.

---

## Stage 0 — Pre-deploy gate on the DEV machine (NOT on GMKtec)

```bash
.venv/bin/python -m pytest tests/ --ignore=tests/e2e -q    # expect: 306 passed
.venv/bin/python -m ruff check app/                          # expect: clean
# browser E2E (auth flow + media gate), optional but recommended:
.venv/bin/python tests/e2e/e2e_375_auth.py                  # expect: 18/18
# production-stack check (Docker, Ubuntu 24.04):
#   docker run --rm -v "$PWD:/app" mp4linux-base bash /app/deploy/qa/linux_compat.sh
#   expect: 12 passed, 0 failed
```

**Gate:** `306 passed` + `ruff clean`. Confirm the release commit is on
`origin/main` and note its short hash — you will fast-forward to it in Stage 3.

---

## PHASE A — code upgrade + schema migration (auth still off)

### Stage 1 — read-only pre-flight + WAL backup (the safety net)

```bash
cd /home/adelf/projects/tg-video
hostname                                   # mysw
git rev-parse --short HEAD                 # expect 6a3ffb4 (3.5.8) BEFORE
git status --short                         # expect: clean
systemctl is-active tg-video.service        # active
curl -fsS http://127.0.0.1:8080/healthz    # {"status":"ok","telegram_connected":true}

# Record the schema + real data counts (compare after):
.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect("data/data.db")
print("schema", c.execute("select value from meta where key='schema_version'").fetchone()[0])
for t in ("sources","queue","events","sent"):
    print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
PY

# WAL-aware BACKUP (the online SQLite backup API — NOT a `cp` of a live DB):
.venv/bin/python - <<'PY'
import sqlite3, time
src = sqlite3.connect("data/data.db")
dst = sqlite3.connect(f"pre-3.7.5-{time.strftime('%Y%m%d-%H%M%S')}.db")
src.backup(dst); dst.close(); src.close(); print("backup written")
PY
# Verify it is valid (record its name — it is the rollback target):
.venv/bin/python - <<'PY'
import sqlite3, glob
p = sorted(glob.glob("pre-3.7.5-*.db"))[-1]
c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
print(p, "integrity:", c.execute("PRAGMA integrity_check").fetchone()[0])
PY
```

**Gate:** the backup exists **and** `integrity_check == ok`. Do not move it off
the host (it is the local rollback source).

### Stage 2 — (recommended) install FFmpeg

```bash
sudo apt-get install -y ffmpeg
command -v ffmpeg && ffmpeg -version | head -1   # ffmpeg 6.x
command -v ffprobe
```

**FFmpeg is a documented prerequisite for the FULL feature** (video frame
thumbnails). It is **not** required for the app to run: without it the Mini App
works and shows a visible "FFmpeg is not installed" warning, and
`/api/posts/{id}/regenerate-frame` returns a clear 502. Install it to enable
thumbnails; the app degrades gracefully until then.

### Stage 3 — pull the new code (fast-forward only)

```bash
cd /home/adelf/projects/tg-video
git fetch origin
git pull --ff-only origin main      # NO force, NO history rewrite
git rev-parse --short HEAD          # must equal the Stage-0 release commit
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -c "import telethon; print('telethon', telethon.__version__)"  # 1.45.0
```

**Gate:** `git pull --ff-only` succeeds (if refused due to local changes, **STOP**
and investigate — do not force, do not `reset --hard`). Telethon still 1.45.0.

### Stage 4 — restart (triggers the additive v6→v9 migration)

```bash
systemctl restart tg-video.service
```

### Stage 5 — Phase A verification (read-only)

```bash
systemctl is-active tg-video.service                       # active
systemctl status tg-video.service --no-pager -n 30         # startup log, no tracebacks
curl -fsS http://127.0.0.1:8080/healthz                    # telegram_connected: true

.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect("data/data.db")
print("schema", c.execute("select value from meta where key='schema_version'").fetchone()[0])  # 9
for t in ("sources","queue","events","sent"):
    print(t, c.execute(f"select count(*) from {t}").fetchone()[0])   # same as Stage 1
t = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
print("new tables present:", sorted(x for x in t
      if x in {"posts","post_items","accounts","access","access_attempts","allowed_users"}))
print("fk_check", c.execute("PRAGMA foreign_key_check").fetchall())   # [] (empty)
PY
```

**Phase A pass criteria (ALL true):**
- `tg-video.service` active, no tracebacks; `/healthz` → `telegram_connected: true`.
- **schema is `9`**; source/queue/event/sent counts **unchanged** from Stage 1; `fk_check` empty.
- All new tables present, including **`allowed_users`**.
- Mini App still loads through `https://tg-video-proxy.andrey05812andrey05812.workers.dev/`.

> **Stop here if you only want the upgrade.** The app is fully functional with
> auth still off (owner-only, as before). Phase B is the security activation.

---

## PHASE B — activate the release profile (reversible)

### Stage 6 — enable `AUTH_REQUIRED` + `AUTH_MULTI_USER`

```bash
cd /home/adelf/projects/tg-video
printf '\n# 3.7.5 release profile (hardened auth + allow-list)\nAUTH_REQUIRED=1\nAUTH_MULTI_USER=1\n' >> .env
grep -E '^AUTH_(REQUIRED|MULTI_USER)=' .env     # both now 1 (do NOT print the whole .env)
```

> Adding two lines to `.env` is a config change, not a code change; it is the
> only `.env` edit this release makes. Every other key is untouched.

### Stage 7 — restart + owner bootstraps + authorizes users

```bash
systemctl restart tg-video.service
curl -fsS http://127.0.0.1:8080/healthz    # telegram_connected: true (auth on now)
```

Now, in the Mini App (logged in with your Telegram account):
1. **Owner sets the password** — the *set-password* form appears (min 8 chars,
   confirm match). This is the UI bootstrap (no manual API call needed).
2. **Owner authorizes trusted users** — open the **"Доступ"** tab (visible only to
   the owner), enter each trusted person's numeric **Telegram id**, and press
   "Разрешить". An account that is not authorized **cannot** get in even if it
   knows the password.
3. **Each authorized user** opens the Mini App, sees the *password* form, enters
   the password once → access for 7 days.

**Gate:** the owner sets the password and can log in; an authorized user can log
in with the password; an **unauthorized** account (even with the password) is
denied; revoking a user from the "Доступ" tab blocks them immediately.

### Stage 8 — Phase B verification (read-only)

```bash
curl -fsS http://127.0.0.1:8080/healthz     # telegram_connected: true
.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect("data/data.db")
print("access rows    ", c.execute("select count(*) from access").fetchone()[0])            # >= 1 (owner)
print("allowed_users  ", c.execute("select count(*) from allowed_users").fetchone()[0])       # = # users you authorized
print("attempts       ", c.execute("select count(*) from access_attempts").fetchone()[0])     # 0 expected if clean
PY
```

**Phase B pass criteria (ALL true):**
- `/healthz` → `telegram_connected: true`.
- `access` has ≥1 row (the owner's grant); the password is stored hashed.
- The owner + each authorized user can use the Mini App (data **and** media).
- An unauthorized account is blocked (data **and** media) — the media endpoints
  return `403`, not the bytes.
- Revoking a user blocks them immediately; re-allowing requires them to log in
  again.

---

## Rollback

See **`ROLLBACK-PLAN.md`** for the full, honest rollback. Phase B is a two-line
`.env` revert; Phase A is a **preserve-first** backup restore (the post-upgrade
v9 DB — including any allow-list entries and posts created since the upgrade — is
kept before the restore).

---

## Post-deploy: watch 24–48h

- `journalctl -u tg-video.service -f` for the first hour.
- Confirm new posts land in `sent`/`posts`; the Mini App shows real content and
  (if FFmpeg is installed) video frame thumbnails.
- If FFmpeg is not installed, confirm the Mini App shows the warning (not an error).
- Auth events: check `access_attempts` for lockouts; revoke/re-allow users via
  the "Доступ" tab.

---

## Explicit do-NOT-do in this deploy

- Do **not** touch any other service (`mybot`, RailwayWizzard/Postgres, Samba,
  Uptime Kuma, Tailscale, `cloudflared.service`, Flowseal `tg-ws-proxy`).
- Do **not** print, copy, or commit `.env`, `session.session`, or DB contents.
- Do **not** change Telethon (stay 1.45.0). Do **not** `git push --force` /
  `reset --hard` / rewrite history. Do **not** restart the whole server.
- Operate only on `tg-video.service` and (in Stage 6) the two `AUTH_*` lines in
  `.env`; manage the allow-list only through the Mini App / `/api/access/users`.
