# Architecture

tg-video runs on the GMKtec K12 under `tg-video.service`. It combines a
FastAPI web API (the Mini App backend) and a Telethon client (the Telegram
user session) in one process. Two long-running tasks run in one asyncio loop
and finish together.

## Data flow (v3)

```
Telegram sources
  -> NewMessage handler (filter + enqueue)
  -> persistent queue (SQLite)
  -> VideoProcessor worker (re-fetch, rules, dedup, caption)
  -> target forum topic
  -> event history + admin audit
```

## Components

| Module | Responsibility |
|---|---|
| `app.py` | Wiring, event handler, queue worker, clean exit |
| `config.py` | env, Telethon client, MTProxy secret |
| `app/api/__init__.py` | FastAPI app factory |
| `app/api/ops.py` | events/queue/pause/rules/monitoring/backup endpoints |
| `app/core/db.py` | SQLite repository + versioned migrations |
| `app/core/schema_v5.py` | DDL for the reliability layer |
| `app/core/events.py` | event history repository |
| `app/core/queue.py` | durable processing queue (leases, retry, DLQ) |
| `app/core/processor.py` | processing pipeline (rules, captions, albums) |
| `app/core/rules.py` | content filters + caption templates |
| `app/core/pause.py` | source pause state |
| `app/core/quickadd.py` | resolve a username/url/id to a source |
| `app/core/backup.py` | read-only backup inspection |
| `app/core/auth.py` | initData validation |
| `app/core/avatars.py` | profile-photo cache |
| `app/core/sources.py` | channel/group classification + cache |
| `static/ui-logic.js` | frontend logic |
| `index.html` | Mini App panel |

## Reliability

- **Queue**: tasks persist in SQLite; `pending -> processing -> succeeded`.
  Leases + startup `recover()` re-claim tasks left mid-flight. A unique
  `(source_id, tg_msg_id)` key and the `sent` ledger prevent duplicates.
- **Retry**: exponential backoff, max attempts, then `dead_letter`. `retry_wait`
  tasks become `pending` when due.
- **Recovery**: on start, `Queue.recover()` re-queues `processing` and due
  `retry_wait` tasks; startup is recorded as an event.
- **Idempotency**: a task is never re-sent if already in `sent`; message is
  re-fetched from Telegram and filters re-applied each attempt.

## Rule inheritance

Effective per-message rules: source-level > category-level > global. The
legacy per-category `min_seconds` remains the category default for
`min_duration` unless explicitly overridden.

## Public chain

Telegram Mini App -> Cloudflare Worker
(tg-video-proxy.andrey05812andrey05812.workers.dev) -> Tailscale Funnel
(mysw.taildbba3c.ts.net) -> FastAPI loopback :8080. OpenAPI/docs are
disabled; `/healthz` returns only minimal status.
