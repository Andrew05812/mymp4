# Topics API (`/api/topics`)

All endpoints require auth (valid Telegram `initData` / owner). Each mutation is
serialized with `@locked` and recorded in the audit log.

## List + routing mode

### `GET /api/topics`
```json
{ "routing_mode": "legacy", "topics": [ { …topic… }, … ] }
```
Returns the active routing mode and every Topic (enabled and disabled).

### `PUT /api/topics/routing-mode`
```json
{ "routing_mode": "topics" }
```
Body: `routing_mode` ∈ `legacy | topics`. Anything else → `400`.
Returns `{ "ok": true, "routing_mode": "<new>" }`.

## Topic CRUD

### `POST /api/topics`  (create)
Body = a Topic payload (below). `name` is required (`400` if blank); a duplicate
`name` → `409`. Returns `{ "ok": true, "id": <id> }`.

### `GET /api/topics/{topic_id}`
Returns the Topic, or `404` if missing.

### `PATCH /api/topics/{topic_id}`  (full update)
Body = full Topic payload (the policy is sent **flat**, i.e. the content-type /
numeric / keyword / caption fields are top-level, not nested). `404` if missing,
`400` if `name` blank. Returns `{ "ok": true }`.

### `DELETE /api/topics/{topic_id}`
Removes only the `topics` row. `404` if missing. **Never** touches `posts`,
`post_items`, `sent`, `queue`, `events`. Returns `{ "ok": true }`.

## Topic payload

```json
{
  "name": "Кино", "enabled": true,
  "chat_id": -1001234567890, "topic_id": 7,
  "priority": 1,
  "source_ids": [12, 34], "category_ids": [],
  "allow_video": true, "allow_video_note": null, "allow_animation": false,
  "allow_photo": false, "allow_document": true, "allow_album": true,
  "min_duration": 30, "max_duration": null, "min_size": null, "max_size": null,
  "min_resolution": null, "max_resolution": null,
  "include_keywords": null, "exclude_keywords": "тизер",
  "keyword_mode": "any", "caption_mode": "original",
  "caption_template": null
}
```
`null` on a policy field means "inherit the `RuleConfig` default".

## Preview (uses the SAME `evaluate()` as the send path)

### `POST /api/topics/{topic_id}/preview`
Body (all optional): `{ "post_id": 5, "media_type": "video", "text": "…",
"meta": {"duration": 120}, "date": "", "time": "" }`.
When `post_id` is given the post's type/caption/source/category are used;
otherwise `media_type`/`text`/`meta` drive the check directly.
```json
{
  "topic_id": 1, "topic_name": "Кино", "enabled": true,
  "media_type": "video",
  "compatible": true, "reason": null,
  "types": { "video": {"allowed": true, "reason": null}, "photo": {"allowed": false, "reason": "тип «photo» не разрешён"}, … },
  "caption": "капшион, который реально уйдёт",
  "items_count": 0,
  "album_note": null
}
```

### `POST /api/topics/route-preview`
Body: `{ "post_id": 5 }`. For one concrete post, returns which Topics would
receive it and the deduplicated destinations — using the same `evaluate()`:
```json
{
  "post_id": 5, "routing_mode": "topics",
  "route": [ {"topic_id": 1, "topic_name": "Кино", "allowed": true, "reason": null} ],
  "destinations": [ {"chat_id": -1001234567890, "topic_forum_id": 7} ],
  "topic_names": { "1": "Кино" }
}
```

## Errors

| Code | Meaning |
|---|---|
| `401` | no/invalid initData (all endpoints) |
| `400` | blank name; invalid `routing_mode`; missing `name` on update |
| `404` | topic/post not found |
| `409` | duplicate topic name on create |
| `503` | post library unavailable on a post-based preview |
