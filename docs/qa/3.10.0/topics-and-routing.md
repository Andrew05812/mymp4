# Topics & Routing Model

## A Topic

```
Topic {
  id, name (UNIQUE), enabled,
  chat_id        -- destination chat (NULL → TARGET_CHAT)
  topic_id       -- forum thread reply_to (NULL → channel root)
  priority       -- higher first when several Topics match
  source_ids[]   -- scope (empty → all sources)
  category_ids[] -- scope (empty → all categories)
  policy {       -- flat projection of RuleConfig
    allow_video, allow_video_note, allow_animation, allow_photo,
    allow_document, allow_album,          -- content types
    min_duration, max_duration, min_size, max_size,
    min_resolution, max_resolution,        -- numeric gates
    include_keywords, exclude_keywords, keyword_mode,  -- keyword gates
    caption_mode, caption_template          -- caption handling
  }
}
```

## Scope matching (`topic_matches_scope`)

A Topic is *in scope* for a post when:
- `source_ids` is empty **or** contains the post's `source_id`, **and**
- `category_ids` is empty **or** contains the post's `category_id`.

Empty scope = "match everything" (the least-surprising default).

## Compatibility (`topic_compatible`)

For each content type the policy allows, the decision runs the **same**
`rules.evaluate(RuleConfig, media_type, meta, text)` used at send time. If the
post's type is allowed **and** it passes the numeric + keyword gates, the Topic
accepts it; otherwise it is rejected with a human-readable reason.

## Routing + destination dedup

```
route = []
for t in enabled_topics ordered by (-priority, id):
    if in_scope(t):
        allowed, reason = topic_compatible(t, media_type, meta, text)
        route.append({topic_id, topic_name, priority, allowed, reason})

destinations = dedup_by( (chat_id, topic_id) over allowed route entries )
```

- A post **may** be delivered to several Topics (different destinations).
- A **concrete** `(chat_id, topic_id)` destination receives the post **at most
  once**, even if multiple Topics resolve to it. Dedup keeps the first (highest
  priority) Topic that produced that destination.
- If **no** Topic accepts the post → it is `filtered` (honest reason logged),
  never dropped silently.

## Albums

An album is fetched **once** and sent **intact** to each matched destination
(`send_album` per destination). It is never split into per-file sends. This
preserves Telegram's media-group semantics and the user's "album = one unit"
expectation.

## Delivery + retry safety

```
already = set(queue.get_delivered_dests(task_id))
to_send = [d for d in destinations if key(d) not in already]
if not to_send: complete(); return succeeded          # idempotent no-op
for d in to_send:
    send to d (album or single)
    record key(d) in delivered_dests (committed after each success)
    on transient error → queue.fail(retry)  # only missing dests remain on retry
mark_sent(); complete()
```

This means a mid-delivery failure retries **only the destinations that did not
go out**, so the user is never double-posted to a destination that already
received the video.

## Legacy mode (default)

When `routing_mode == "legacy"`, the processor runs the original single-target
path (rules → `TARGET_CHAT` + category `topic_id`). Topics are ignored entirely.
This is the 3.9.0 behaviour, unchanged.
