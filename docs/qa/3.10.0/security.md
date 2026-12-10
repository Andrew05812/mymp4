# Security — FR-08 Topics

## Authentication

Every `/api/topics*` endpoint is behind the same `auth_dep` (Telegram `initData`
HMAC verification / owner) as all other operator endpoints. `e2e_393` asserts a
no-auth `GET /api/topics` → **401**. No Topics operation is reachable unauthenticated.

## Input validation

- **Name:** required, trimmed; duplicate → `409` (enforced in the API and unique
  in the schema).
- **`routing_mode`:** whitelisted to `legacy | topics`; anything else → `400`
  (enforced in both `db.set_routing_mode` and the API).
- **IDs / numbers:** parsed as `int` in the UI and validated by Pydantic
  (`chat_id`, `topic_id`, `priority`, `min_*/max_*` are typed `int | None`);
  `source_ids`/`category_ids` are parsed to integer lists (non-numeric dropped).
- **Keyword/caption text:** treated as opaque strings, stored as TEXT; never
  interpolated into SQL (all DB access is parameterised).

## SQL injection

All Topics DB access uses parameterised queries (`?` placeholders) — including
the upsert `INSERT … ON CONFLICT(name) DO UPDATE` (the dynamic part is only the
**column list**, built from a fixed whitelist `POLICY_FIELDS`/known columns, never
from user values). No string-built SQL from user input.

## Path traversal / file access

Topics introduce no file I/O, no path handling, no URL building. Previews read
from the in-process post store (by integer `post_id`) — no path traversal
surface.

## Secret / PII exposure

- Topics store no secrets, no tokens, no Telegram session material.
- Audit log records the topic **name/id** on mutation, not policy content or
  captions.
- No secrets in logs, diffs, commits, or screenshots (verified in the QA set).

## DoS / resource

- `route_topics` iterates enabled Topics in priority order; Topics are a small,
  operator-managed set (dozens, not millions). `allowed_destinations` dedups in
  O(n). No unbounded allocation from a single request.
- The preview endpoints are single-row reads + a pure `evaluate()` — O(1) per
  content type (≤ 6 types).

## What we did NOT weaken

- The existing `sent` ledger, queue idempotency, initData HMAC check, owner
  allow-list/lockout, and `@locked` serialization are all unchanged.
- Deleting a Topic cannot free user data or bypass the history-preserving
  guarantees.

## Note (unchanged from 3.9.0)

The app remains a single authenticated Mini App behind the Cloudflare Worker +
Tailscale Funnel. Topics do not change the network/auth perimeter.
