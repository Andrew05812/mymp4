# tg-video

Telegram userbot and Mini App for monitoring channels and group chats and
forwarding videos to Telegram forum topics. FastAPI backend + a modern
Telegram Mini App control panel.

**Public Mini App:** https://tg-video-proxy.andrey05812andrey05812.workers.dev/

Source code lives on GitHub. Secrets, the Telegram user session, and the
runtime SQLite database stay on the GMKtec mini PC only.

## Features

- Sources are **channels and group chats** (plain groups, supergroups,
  megagroups, forums). Private chats and bots are excluded.
- Real automatic forwarding of qualifying videos from assigned sources into
  the configured forum topics, with deduplication and FloodWait handling.
- Mini App panel: search, combinable filters (type / assignment / category),
  sorting, bulk assign/unassign, and full category management.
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
