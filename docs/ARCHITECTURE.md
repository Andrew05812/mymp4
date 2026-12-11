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
| `app.py` | Wiring, event handler, queue worker, degraded-mode startup, clean exit |
| `config.py` | env, Telethon client, MTProxy secret |
| `app/api/__init__.py` | FastAPI app factory |
| `app/api/ops.py` | events/queue/pause/rules/monitoring/backup/posts/media endpoints |
| `app/core/db.py` | SQLite repository + versioned migrations |
| `app/core/schema_v5.py` | DDL for the reliability layer |
| `app/core/events.py` | event history repository |
| `app/core/queue.py` | durable processing queue (leases, retry, DLQ) |
| `app/core/processor.py` | processing pipeline (rules, captions, albums) |
| `app/core/rules.py` | content filters + caption templates |
| `app/core/pause.py` | source pause state |
| `app/core/quickadd.py` | resolve a username/url/id to a source |
| `app/core/backup.py` | read-only backup inspection |
| `app/core/posts.py` | captured-posts store (items, frames, captions) |
| `app/core/frames.py` | ffmpeg frame extraction for video posts |
| `app/core/media_cache.py` | on-demand asset cache (atomic writes) |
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
- **Degraded startup (fixed 2026-12-12)**: the HTTP server no longer waits on
  the Telegram connect. The initial connect runs in its own task bounded by
  `TG_CONNECT_TIMEOUT` (default 30 s); on timeout or network failure the API
  starts anyway in degraded mode — `/healthz` honestly reports
  `telegram_connected=false`, the queue worker stays gated off (the durable
  queue resumes on reconnect, nothing is claimed while disconnected) and a
  background lifecycle task retries the whole connect every
  `TG_RECONNECT_DELAY` (default 10 s) until it succeeds. Session-level
  failures (revoked key, unauthorized session) stay fatal: the process exits
  so systemd reports the failure instead of retrying forever. A transient
  mid-run drop reconnects inside Telethon and never restarts the web server
  (only a real disconnect does). APIs that need the session answer honestly
  (`DownloadFailed` → HTTP 502), never hang. Regression:
  `tests/test_telegram_resilience_20261212.py`, `tests/test_startup_degraded.py`.

## Rule inheritance

Effective per-message rules: source-level > category-level > global. The
legacy per-category `min_seconds` remains the category default for
`min_duration` unless explicitly overridden.

## Media pipeline (fixed 2026-12-11)

Captured posts must show their real assets (photos, videos, documents) in the
Mini App. The 2026-12-11 fix removed the silent-failure defect where
Telethon's `download_media("<bare file_id>")` returned `None` for every
userbot message — bare numeric file ids are bot file ids only — so every
preview showed «недоступно» and no video ever played.

- **Resolution**: `media_cache.get_or_download()` resolves the source Message
  first (`get_messages`) and downloads through that object; a bare file_id is
  only a last-resort fallback. A silent no-op (client returns without writing
  anything) is a `DownloadFailed`, never a silent miss.
- **Atomic cache**: downloads land as `*.part` and are `os.replace`d into the
  media cache; a per-key lock makes concurrent requests share one download.
- **Honest errors**: source message deleted at Telegram → `SourceGone` →
  HTTP 410 («удалено» in the UI); fetch fails now → HTTP 502; degenerate
  item → 404. Failures are logged and shown, never masked as success.
- **Native playback**: a `<video src>` element cannot send `X-Init-Data`, so
  the media route also accepts a short-lived HMAC ticket issued by
  `media-ticket` (key derived from the bot token with domain separation,
  TTL 900 s, bound to one `(post, pos)` pair). Bytes stream with HTTP
  Range/206 for progressive playback with sound in the Telegram WebView.
  Media never becomes public: tickets expire and unlock exactly one item.
- **Content sniffing**: response types come from magic bytes (MP4, JPEG,
  PNG, GIF, WebM, PDF) — Telegram "animations" are H.264 MP4, never
  image/png.
- **Frames**: the first video download schedules ffmpeg frame generation in
  the background; card previews use the frame JPEG (zero video traffic) and
  «Новый кадр» re-runs generation on demand.
- **Crypto speedups**: `cryptg` (optional, listed in requirements.txt)
  accelerates Telethon's cryptography; the pure-python fallback remains.

## Public chain

Telegram Mini App -> Cloudflare Worker
(tg-video-proxy.andrey05812andrey05812.workers.dev) -> Tailscale Funnel
(mysw.taildbba3c.ts.net) -> FastAPI loopback :8080. OpenAPI/docs are
disabled; `/healthz` returns only minimal status.
