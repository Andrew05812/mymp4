# Architecture

tg-video is a single deployment running on the GMKtec K12 under
`tg-video.service`. It combines a FastAPI web API (the Mini App backend)
and a Telethon client (the Telegram user session) in one process. The two
long-running tasks run in one asyncio loop and finish together.

## Components

| Module | Responsibility |
|---|---|
| `app.py` | Wiring, event handler, clean exit |
| `config.py` | env, Telethon client, MTProxy secret |
| `app/api/__init__.py` | FastAPI app factory |
| `app/core/auth.py` | initData validation |
| `app/core/db.py` | SQLite repository + migrations |
| `app/core/sources.py` | channel/group classification + cache |
| `app/core/forward.py` | video detection + forwarding |
| `static/ui-logic.js` | frontend logic |
| `index.html` | Mini App panel |

## Source types

Telethon 1.45 sets both `is_channel` and `is_group` on megagroups (incl.
forums). Each dialog is resolved to a single kind: is_user -> excluded,
is_group -> GROUP, is_channel (not group) -> CHANNEL. This avoids duplicates.

## Forwarding

The NewMessage handler looks up a route from the sources table. It ignores
outgoing and private messages, detects a real video (not gif/video_note),
checks dedup, enforces minimum duration, sends to the category topic, and
marks sent only after success. FloodWait is handled with a bounded retry.

## Public chain

Telegram Mini App -> Cloudflare Worker (tg-video-proxy.andrey05812andrey05812.workers.dev)
-> Tailscale Funnel (mysw.taildbba3c.ts.net) -> FastAPI loopback.

OpenAPI/docs are disabled and the health endpoint returns only minimal status.
