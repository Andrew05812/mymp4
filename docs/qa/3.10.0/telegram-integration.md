# Telegram Integration (the real-TG surface)

This document is explicit about which parts run against **real Telegram** and
which are exercised only locally.

## How Topics reach Telegram

In `topics` mode, `_process_topics` sends each destination via the existing
`TelegramSink`:

- **Single media:** `await sink.send_file(chat_id, msg.media, caption=caption,
  reply_to=topic_id)`
- **Album:** `await sink.send_album(chat_id, [item.media, …], caption=caption,
  reply_to=topic_id)`

where `chat_id` is the Topic's `chat_id` (or `TARGET_CHAT` when null) and
`topic_id` is the Topic's forum-thread id (the `reply_to` that pins the post to
a specific forum topic; null → channel root).

So the **only** new Telegram surface is "send to an arbitrary `(chat_id,
reply_to=topic_id)` pair" — the same `send_file`/`send_album` calls the app
already uses, parameterised per Topic. No new MTProto methods, no new session
handling, no changes to the Flowseal/MTProxy path.

## What is REAL-TG verified (this release)

- The app boots, connects through Flowseal `127.0.0.1:1443`, and stays
  `telegram_connected: true` (verified on the fixture + production health checks).
- Reading the catalog / posts from real channels (the 3.9.0 capability, unchanged).

## What is NOT real-TG verified (honest)

- **Actual forum-topic delivery** (`reply_to=topic_id` to a real forum channel)
  is **BLOCKED**: there is no safe test channel / second reading account, and we
  will not post to production working channels. The routing *decision* (which
  Topics match, the dedup, the album-as-unit, the per-dest dedup) is fully
  unit- and E2E-tested; the final network send to a real forum topic is not.
- The `TelegramSink.send_file`/`send_album` `reply_to` path itself is the same
  code 3.9.0 already uses for category topics, so it is not new risk — but its
  behaviour with a *Topic-supplied* `topic_id` has not been exercised on real
  Telegram in this release.

## Consequence for "VERIFIED"

Because of the above, FR-08's delivery is **VERIFIED-LOCAL** (decision + plumbing
proven) and **BLOCKED** for the real-TG forum send. See
`real-telegram-acceptance.md` for the per-item breakdown and `known-limitations.md`.
