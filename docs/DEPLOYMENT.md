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

The app binds only to loopback. The public path is:

```
Telegram Mini App
  → Cloudflare Worker: https://tg-video-proxy.andrey05812andrey05812.workers.dev/
  → Tailscale Funnel:  https://mysw.taildbba3c.ts.net/
  → FastAPI loopback:  127.0.0.1:8080
```

The Cloudflare Worker proxies to the existing Tailscale Funnel, which serves
the loopback API. OpenAPI/docs are disabled, so only the intended endpoints
are exposed. Do not edit `cloudflared.service`, the Worker, or the Funnel
unless the public-access task explicitly requires it.

## Updating

```bash
cd /home/adelf/projects/tg-video
git pull
.venv/bin/python -m compileall -q app.py app/ config.py
.venv/bin/python -m pytest tests/ -q
.venv/bin/ruff check app/ app.py
sudo systemctl restart tg-video.service
sudo systemctl status tg-video.service
curl -fsS http://127.0.0.1:8080/healthz
```

## Runtime data policy

Keep these files only on the mini PC:

- `.env`
- `data/session.session`
- `data/data.db` and SQLite WAL files
- temporary QR image during login

The repository's `.gitignore` excludes these paths. Back them up only to a
private encrypted destination.
