# Deployment on GMKtec K12

The repository stores source code and deployment templates only. Runtime
state remains on the mini PC.

## Runtime dependencies

- Ubuntu Server 24.04
- Python 3.12+
- Docker with the Flowseal `tg-ws-proxy-test` container (MTProto proxy)
  listening on `127.0.0.1:1443`
- Telegram API credentials from https://my.telegram.org
- Bot token for Telegram Mini App `initData` verification
- A forum-enabled destination supergroup

## First deployment

Run as the Linux user `adelf`:

```bash
mkdir -p ~/projects
cd ~/projects
git clone https://github.com/Andrew05812/mymp4.git tg-video
cd tg-video
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
mkdir -p data
chmod 700 data
```

Edit `.env` on the server. Set `API_ID`, `API_HASH`, `BOT_TOKEN`,
`OWNER_ID` and `TARGET_CHAT`. The example file contains placeholders only.

## Flowseal MTProxy secret

The application reads the installed proxy secret from:

`/home/adelf/.config/tg-ws-proxy-test/proxy.env`

Keep its permissions restrictive:

```bash
chmod 700 /home/adelf/.config/tg-ws-proxy-test
chmod 600 /home/adelf/.config/tg-ws-proxy-test/proxy.env
```

The application expects a 32-character hexadecimal secret and automatically
prepends the `dd` MTProxy mode prefix. It connects to `127.0.0.1:1443`; this
is MTProto, not SOCKS5.

## Create the Telegram user session

```bash
.venv/bin/python login_qr.py
```

Scan the QR code using Telegram → Settings → Devices → Link Desktop Device.
The session is saved in `data/session.session`. Do not copy it to GitHub.

## Foreground verification

```bash
.venv/bin/python app.py
curl -fsS http://127.0.0.1:8080/healthz
```

Expect `{"status":"ok","telegram_connected":true}`.

## Enable background service

```bash
sudo install -m 0644 deploy/tg-video.service /etc/systemd/system/tg-video.service
sudo systemctl daemon-reload
sudo systemctl enable --now tg-video.service
sudo systemctl status tg-video.service
journalctl -u tg-video.service -f
```

## Public Mini App URL

The app binds only to loopback. The public paths (12.12.2026, Plan A):

```
Primary (Telegram WebView, all devices with Funnel-edge reachability):
  Telegram Mini App
    → Tailscale Funnel:  https://mysw.taildbba3c.ts.net/
    → FastAPI loopback:  127.0.0.1:8080

Fallback (egress where the Funnel edge 185.40.234.0/24:443 is blocked/slow,
  e.g. mobile-carrier networks):
  Telegram Mini App (button «🌐 Открыть (RU)»)
    → VPS mysw-gw nginx:  https://84.54.56.81:8443/   (LE IP certificate)
    → tailnet https 100.116.158.118:443 (SNI, proxy_ssl_verify on, depth 4)
    → Tailscale Funnel → FastAPI loopback: 127.0.0.1:8080
```

The Cloudflare Worker `tg-video-proxy…workers.dev` has been globally broken
since 10.12.2026 (HTTP 525, Cloudflare-side) and is NOT an entry point.
OpenAPI/docs are disabled, so only the intended endpoints are exposed.
Both entries are the same application on the same machine; the VPS hop adds
no state. VPS-side changes live in gmktec-infra (Plan A, `ssh-system/portal/
mymp4-fallback.conf`). Do not edit `cloudflared.service`, the Worker, or the
Funnel unless the public-access task explicitly requires it.

## Updating

Responsibilities are split between the dev machine (or CI) and the production
mini PC. **Full QA is NOT run on the production server.**

### 1. Pre-deploy QA — on the dev machine / CI (NOT on GMKtec)

Run the full test suite locally against isolated temp databases before a
release is allowed to deploy. This is a **gate**: do not deploy until these
pass locally.

```bash
# Windows dev machine (or CI)
python -m pytest tests/            # uses per-test temp SQLite (tmp_path)
node --test tests/frontend/        # frontend logic tests
python -m ruff check app/ app.py   # lint
```

All tests use throwaway SQLite databases under `tmp_path` (see `tests/conftest.py`);
they never open `data/data.db`. Do not point tests at the production DB.

### 2. Deployment — on GMKtec (production)

```bash
cd /home/adelf/projects/tg-video
# WAL-aware backup BEFORE touching code (SQLite online backup API, not `cp`):
python3 - <<'PY'
import sqlite3, time
s = sqlite3.connect("data/data.db")
d = sqlite3.connect(f"/home/adelf/backups/tg-video/backup-$(date +%Y%m%d-%H%M%S).db")
with d: s.backup(d)
PY
git pull                                            # fast-forward to the released commit
.venv/bin/python -m compileall -q app.py app/ config.py   # syntax/import check only
sudo systemctl restart tg-video.service
```

`compileall` is a safe compile/import check and is the only code-level check
performed on the server. **Do not run `pytest` or `ruff` on the production
server** — they are part of pre-deploy QA, not deployment.

### 3. Post-deploy verification — on GMKtec (read-only)

```bash
sudo systemctl status tg-video.service
curl -fsS http://127.0.0.1:8080/healthz
journalctl -u tg-video.service --since "1 min ago" --no-pager
```

Expect `telegram_connected:true`, the worker started, and the existing queue
preserved. Read the queue only with a read-only connection:

```bash
python3 -c "import sqlite3; c=sqlite3.connect('file:data/data.db?mode=ro',uri=True); c.execute('PRAGMA query_only=ON'); print(c.execute('SELECT status,COUNT(*) FROM queue GROUP BY status').fetchall())"
```

> **Database safety.** Never run tests, manual `INSERT`/`UPDATE`/`DELETE`,
> `VACUUM`, or any schema change against `data/data.db` on the production
> server, and never restore an old backup over a live database. Production
> checks are read-only. If a release fails, roll back by reverting to the
> previous commit (`git checkout <commit> -- <files>`) and restarting the
> service; restore a database backup only as an explicitly reviewed, last-resort
> action.

## Runtime data policy

Keep these files only on the mini PC:

- `.env`
- `data/session.session`
- `data/data.db` and SQLite WAL files
- temporary QR image during login

The repository's `.gitignore` excludes these paths. Back them up only to a
private encrypted destination.
