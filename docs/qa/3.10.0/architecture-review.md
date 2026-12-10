# Architecture Review — FR-08 Topics

## Where Topics fits

```
Telegram message
      │
      ▼
Queue (per (source, msg) idempotency) ──► claim
      │
      ▼
VideoProcessor.process()
      │
      ├── routing_mode == "legacy" (DEFAULT)  ──►  historical single-target path
      │        (resolver.evaluate_message → one TARGET_CHAT + category topic_id)
      │
      └── routing_mode == "topics"  (opt-in)   ──►  _process_topics()
                 │
                 ├── topics.route_topics(...)          # which Topics match
                 ├── topics.allowed_destinations(...)  # dedup (chat, forum)
                 ├── fetch album once (intact)
                 └── for each destination: sink.send_file / send_album(reply_to=forum)
                        └── queue.set_delivered_dests()  # per-dest dedup log
```

## Key decisions

1. **Additive + opt-in.** `routing_mode` defaults to `legacy`. Until the operator
   switches to `topics`, the send path is **byte-for-byte the 3.9.0 behaviour**.
   This makes the migration safe and the rollback trivial (flip the mode back).

2. **One policy engine, no fork.** A Topic's content rules are stored as a flat
   projection of `RuleConfig` and converted back to a `RuleConfig` at decision
   time. Both the **preview** and the **send** call the same
   `rules.evaluate()` / `rules.apply_caption()` — so the UI preview is exactly
   what gets delivered. No second, drifting rule implementation.

3. **Routing decision is pure & testable.** `route_topics(topics, source_id,
   category_id, media_type, meta, text)` returns a decision list; 
   `allowed_destinations()` collapses duplicates by `(chat_id, topic_id)`.
   The processor only *executes* the already-decided destinations. This keeps the
   Telegram I/O thin and the routing logic fully unit-testable.

4. **Per-destination delivery log.** Multi-destination delivery needs to survive
   retries without re-sending. `queue.delivered_dests` (a JSON list of
   `"chat:forum"` on the task row) records what already went out; a retry only
   sends to the missing destinations. Combined with the existing `sent` ledger
   and the queue's own `(source, msg)` idempotency.

5. **History is sacred.** Deleting/disabling a Topic touches only the `topics`
   table. `posts`, `post_items`, `sent`, `queue`, `events` are never modified by
   Topic CRUD.

6. **Destination semantics.** A Topic's `chat_id` defaults to the configured
   `TARGET_CHAT` when null; `topic_id` is the forum thread `reply_to` (null →
   post to the channel root, as today's category path does). So a Topic generalises
   the existing "one chat + category topic" to "N chats/topics".

## Module responsibilities

| Module | Responsibility |
|---|---|
| `app/core/topics.py` | Model + policy conversion + scope + compatibility + routing + dedup + preview |
| `app/core/db.py` | v10 migration; Topics CRUD; `get/set_routing_mode` |
| `app/core/processor.py` | Executes routing (legacy or topics); albums; per-dest dedup |
| `app/api/ops.py` | HTTP surface (`/api/topics*`) |
| `static/ui-ops.js` | «Топики» tab UI + preview |

## What did NOT change

- The legacy single-target send path (rules resolve → `TARGET_CHAT` + category
  topic) is untouched.
- Queue lifecycle, events, dedup ledger, backup, auth, multi-account reading —
  all unchanged.
- No new dependency; no new service; no new network surface.
