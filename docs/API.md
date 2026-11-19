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
