# HTTP API

The FastAPI app binds to `127.0.0.1:8080`. All `/api/*` routes require a
valid Telegram Mini App `initData` sent in the `X-Init-Data` header. The
server validates the HMAC signature, the freshness window, and that the
`user.id` matches the configured owner. OpenAPI/docs are disabled.

## Auth

Header `X-Init-Data: <raw initData from Telegram.WebApp.initData>`.

A missing or invalid signature returns `401`, a valid signature from a
non-owner user returns `403`.

## Endpoints

### GET /healthz

Public, no auth. Returns:

```json
{ "status": "ok", "telegram_connected": true }
```

### GET /api/state

Auth. Returns categories and sources:

```json
{
  "categories": [
    { "id": 1, "name": "JAV", "topic_id": 10, "min_seconds": 30, "source_count": 2 }
  ],
  "sources": [
    { "id": -100111, "title": "News", "kind": "channel", "category_id": 1,
      "username": null, "members": 1200 }
  ]
}
```

`kind` is `"channel"` or `"group"`. Sources come from the in-memory cache
(refreshed via `/api/refresh`).

### GET /api/refresh

Auth. Re-enumerates Telegram dialogs and rebuilds the source cache.

```json
{ "ok": true, "count": 12, "updated": 1700000000.0 }
```

A concurrent refresh is de-duplicated by a lock.

### POST /api/categories

Auth. Body: `{ "name": "...", "topic_id": 10, "min_seconds": 30 }`.
Returns `{ "ok": true, "id": 1 }`.

### PUT /api/categories/{id}

Auth. Body same as POST. `404` if the category does not exist.

### DELETE /api/categories/{id}

Auth. Removes the category and its source assignments. `404` if missing.

### POST /api/assign

Auth. Two forms:

Single:
```json
{ "channel_id": -100111, "category_id": 1 }
```
`category_id: null` unassigns the source.

Bulk:
```json
{ "channel_ids": [-1001, -1002], "category_id": 1 }
```
`category_id: null` bulk-unassigns.

Unknown category returns `404`; a bulk list with no `channel_id` returns
`400`.

## Validation

- `topic_id` must be a positive integer.
- `min_seconds` must be between 0 and 86400.
- Source and category IDs are validated server-side, not only in the UI.

## Operational endpoints (v3.0, all require owner initData auth)

| Method & path | Purpose |
|---|---|
| GET `/api/events` | Paged history (etype, source_id, status, q, since, until, limit, offset) |
| GET `/api/events/stats` | Event type list + last-24h counts |
| GET `/api/events/types` | Distinct event types |
| GET `/api/queue` | Queue items + status counts + paused flag |
| POST `/api/queue/pause` / `/resume` | Pause / resume the queue worker |
| POST `/api/queue/retry` | Retry `{task_ids}` or all failed/dead-letter |
| POST `/api/queue/{id}/retry` | Retry one task |
| POST `/api/queue/{id}/cancel` | Cancel a pending/retry task |
| POST `/api/sources/pause` | Pause `{channel_ids, duration}` (indefinite/1h/6h/12h/24h) |
| POST `/api/sources/resume` | Unpause `{channel_ids}` |
| POST `/api/sources/{id}/pause` / `/resume` | Single source pause/resume |
| GET `/api/pauses` | List paused sources |
| GET `/api/rules/source/{id}` | Effective rules for a source |
| PUT `/api/rules/source/{id}` | Set source-level rules |
| GET `/api/rules/category/{id}` | Category rule overrides |
| PUT `/api/rules/category/{id}` | Set category rules |
| GET/PUT `/api/rules/global` | Global rules |
| POST `/api/rules/preview` | Render a caption preview |
| GET `/api/monitoring` | Sources/queue/category summary |
| GET/PUT `/api/settings` | Read/write settings (queue tuning, ai flag) |
| GET `/api/export` | JSON export of configuration (no secrets) |
| POST `/api/import` | Import configuration (version-validated) |
| POST `/api/add-source` | Resolve a username/url/id to a source |
| GET `/api/backup` | Latest backup, integrity, free space |
| GET `/api/audit` | Admin audit log |

All routes require a valid, fresh `X-Init-Data` header signed by a trusted bot
token and the owner allowlist. OpenAPI/docs stay disabled.

## Posts & media endpoints (media pipeline fixed 2026-12-11)

Captured posts (source-message snapshots with their real assets) and media
streaming. All of these require the usual auth gate except the media stream
itself, which additionally accepts a short-lived ticket (below).

| Method & path | Purpose |
|---|---|
| GET `/api/posts` | Captured post list (kind, caption, item count). 3.12.0: `?q=` is a FULL partial-match search (normalized Unicode case-insensitive text in caption AND attached file names, PARTIAL post number «1623»→№41623, deterministic relevance ranking; see DATABASE.md «Search index») |
| GET `/api/posts/{id}` | One post: items (`pos`, `media_type`, `file_name`, `file_size`), rendered caption, source, original link |
| GET `/api/posts/{id}/media?pos=N` | Actual asset bytes for item position N (1–10). Auth: `X-Init-Data` header OR query `exp`+`ticket`. **3.12.0:** video/animation/video-note/document items are STREAMED straight from the original Telegram file via Telethon `iter_download` — only the requested `Range` slice is fetched, nothing is written to the media-cache, and the iterator is closed when the client disconnects. Full `200` (no Range) / `206` (Range) / `416` (unsatisfiable, `Content-Range: bytes */size`), `HEAD` supported (no body, no fetch). Content-type from the stored `file_name` extension, fallback by media type. Photos keep the 3.11.x bounded full-download path (magic-byte sniffed). The old "serve the generated frame JPEG instead of the video" shortcut is removed — `/media` always returns real file bytes (frames are a `/thumb` asset); a single video's card frame is still generated in the background after first access. |
| POST `/api/posts/{id}/media-ticket?pos=N` | Issue a streaming ticket `{ "exp": <unix>, "ticket": "<32-hex>" }`: HMAC-SHA256 over `post:pos:exp`, key derived from the bot token (domain-separated), TTL 900 s, valid for exactly one `(post, pos)` pair. `503` when the ticket feature is disabled (no key configured). |
| POST `/api/posts/{id}/regenerate-frame` | Re-run ffmpeg frame extraction for a video post (`502` when the source was deleted at Telegram) |
| POST `/api/posts/{id}/delete` | Remove a captured post |
| GET `/api/frames/{name}` | Generated frame image (jpg/png), path-traversal safe, same auth gate |

Media status codes are honest, never a silent success: `410` — the source
message was deleted at Telegram (the UI shows «удалено»); `502` — the bytes
cannot be fetched right now (download failed, or the client produced no file);
`404` — unknown post/item or a degenerate item; `401`/`403` — missing or
invalid auth, or no access grant when the gate is on.

**Why tickets exist:** a native `<video src>` element cannot send the
`X-Init-Data` header. The player first requests a ticket (full auth gate),
then streams `GET /api/posts/{id}/media?pos=N&exp=…&ticket=…` with HTTP
Range. Tickets expire, are bound to one item, and never make the media
public.

**3.12.0 streaming contract (why first byte is fast now):** 3.11.x answered
every media request with a FULL `download_media` into the local media-cache
before the first byte — measured in production: a 6.29 MB cold video took
**40.6 s to first byte**. 3.12.0 pulls only the requested Range from
Telegram in 512 KB GetFile chunks (the same `iter_download` machinery full
downloads use, incl. file-reference refresh via `msg_data` and CDN handling),
so the first byte arrives after one chunk (~sub-second) and a closed/switched
player aborts the Telegram transfer (iterator closed) instead of leaking a
full background download. Full videos therefore no longer accumulate in the
media-cache; the bounded 3.11.0 LRU cache (photos, frames) is unchanged.
Multi-range `Range` headers are answered with the FIRST range (media players
send single ranges); a mid-stream network failure truncates the body and the
player resumes with a fresh Range request.
