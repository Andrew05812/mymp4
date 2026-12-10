# Performance & Concurrency

## SQLite concurrency model (unchanged, still correct)

The app keeps the **per-thread connection** model (`db.ThreadLocalConnection`):
each worker/thread gets its own connection to the same WAL file, so concurrent
reads/writes don't block on a single shared handle. This was the 3.9.0 P0 fix
(300 concurrent `GET /api/accounts`: 500s → 0). Topics ride the same model.

## Serialization of read-modify-write

Topic CRUD + `set_routing_mode` are wrapped with the existing `@locked`
decorator (an application-level lock serializing read-modify-write on the DB).
This prevents races such as two concurrent creates of the same name, or a
read-then-write in `update_topic` interleaving. Single-row reads
(`list_topics`, `get_topic`) are plain WAL reads (safe without the lock).

## Routing is O(topics) and pure

`route_topics` is a single in-memory pass over the enabled Topics (no DB hit per
decision — the Topics are loaded once via `list_topics()`). `allowed_destinations`
is O(n) dedup. For a realistic operator set (a few dozen Topics) this is
negligible per post.

## Multi-destination send cost

A post that matches `k` Topics is sent `k` times (once per unique destination).
That is inherent to the feature (the operator opted into multi-destination).
Each send reuses the existing `TelegramSink` (rate-limit / FloodWait aware). A
FloodWait on any destination triggers the queue retry; `delivered_dests` ensures
already-sent destinations are not repeated on the retry.

## Concurrency evidence

- Full 372-test suite (Windows: 371 passed/1 skipped; **Linux: 372 passed/0 skipped** — the 1 delta is a POSIX-only signal test) + Linux Docker run — includes the 300-request
  concurrency test from 3.9.0 (still green).
- `test_topics.py` CRUD under the same DB lock semantics.
- `e2e_393` exercises create/update/delete against a live (in-process) app.

There is no new hot path and no new shared mutable global. The only shared state
is the `topics` table + `queue.delivered_dests`, both written under the same
locks as the rest of the app.
