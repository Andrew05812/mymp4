# tg-video

Telegram userbot and Mini App for monitoring channels and group chats and
forwarding videos to Telegram forum topics. FastAPI backend + a modern
Telegram Mini App control panel.

**Public Mini App:** https://mysw.taildbba3c.ts.net/ (Tailscale Funnel → FastAPI loopback)
**Fallback (Plan A, 12.12.2026):** https://84.54.56.81:8443/ (VPS nginx, тот же Funnel) — для egress,
где edge Funnel (185.40.234.0/24) недоступен (телефоны на mobile-интернете). Кнопки в боте gmk12bot:
«🚀 Открыть Mini App» (Funnel) и «🌐 Открыть (RU)» (VPS :8443). Worker B (workers.dev) — сломан
с 10.12 (HTTP 525, CF-side), в качестве входа не используется; подробности — gmktec-infra (Plan A).

Source code lives on GitHub. Secrets, the Telegram user session, and the
runtime SQLite database stay on the GMKtec mini PC only.

## Features

- Sources are **channels and group chats** (plain groups, supergroups,
  megagroups, forums). Private chats and bots are excluded.
- Real automatic forwarding of qualifying videos from assigned sources into
  the configured forum topics, with deduplication and FloodWait handling.
- Mini App panel: search, combinable filters (type / assignment / category),
  sorting, bulk assign/unassign, and full category management.
- Real media in the Mini App (fixed 2026-12-11): captured photos and videos
  stream from an atomic on-demand cache; videos play in a native `<video>`
  player authorised by short-lived signed tickets and streamed with HTTP
  Range. A source deleted at Telegram shows an honest «удалено» state instead
  of a silent «недоступно».
- Resilient startup (fixed 2026-12-12): the web API comes up even when
  Telegram is unreachable. After `TG_CONNECT_TIMEOUT` the app starts in
  degraded mode — `/healthz` honestly reports `telegram_connected=false` and
  delivery pauses — while a background task reconnects every
  `TG_RECONNECT_DELAY`. The HTTP port never waits on Telegram again, and a
  transient mid-run drop reconnects without restarting the web server.
- Refresh of the source list through Telegram dialogs, with an in-memory
  TTL cache.
- Telegram `initData` validation (HMAC signature, freshness, owner check).
  OpenAPI/docs are disabled on the public surface.

## Structure

```
app.py               application entry point (FastAPI + Telethon + uvicorn)
config.py            env / Telegram client / MTProxy secret helpers
index.html           Telegram Mini App control panel
static/ui-logic.js   pure frontend logic (unit-tested with node)
app/api/__init__.py  FastAPI app factory (dependency-injected)
app/core/db.py       SQLite repository with versioned migrations
app/core/auth.py     Telegram initData validator
app/core/sources.py  channel/group classification + dialog enumeration
app/core/forward.py  video detection + forwarding logic
app/core/posts.py    captured-posts store (items, frames, rendered captions)
app/core/frames.py   ffmpeg frame extraction for video posts
app/core/media_cache.py  on-demand asset cache (atomic writes, honest errors)
static/ui-posts.js   posts list / preview / media player (Mini App)
tests/               pytest backend suite
tests/frontend/      node:test frontend suite
```

See `docs/` for architecture, API, user guide, database, and deployment.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest tests/ -q
node --test tests/frontend/ui-logic.test.js
.venv/bin/ruff check app/ app.py
```

CI (GitHub Actions) runs ruff + backend tests on Python 3.12 and the node
frontend suite on push and pull request.

## Runtime data

`.env`, `data/session.session`, `data/data.db` and WAL files stay on the mini
PC and are git-ignored. Do not copy them to GitHub.
