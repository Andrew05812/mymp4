# Database

Runtime database: `data/data.db` (SQLite, WAL mode). It stays on the mini
PC and is git-ignored. The schema is managed by `app/core/db.py` with
versioned, idempotent, transactional migrations. Current version is **6**.

## Core tables (v1-v3)

### meta
Stores `schema_version` and generic key/value flags.

### categories
`id, name, topic_id, min_seconds`. A positive forum-topic id in the
destination supergroup plus the legacy minimum video duration.

### sources
`channel_id, category_id`. Assignment of a channel/group (by marked peer
id) to a category; `channel_id` is the marked peer id (e.g. `-100...`).

### sent
`chat_id, msg_id`. Deduplication ledger: inserted only after a successful
forward, so a transient error never permanently suppresses a video.

### archived
`channel_id, archived_at`. Archived sources are excluded from processing
with priority over any category assignment.

## Reliability layer (v4-v5)

Defined in `app/core/schema_v5.py`.

### events
Event history. `ts, etype, source_id, source_title, tg_msg_id, media_id,
queue_task_id, dest_chat, status, error, correlation, detail`. Text-only,
no binary data, secrets or personal message bodies.

### queue
Durable processing queue. Fields: `source_id, tg_msg_id, grouped_id,
media_type, detected_at, enqueued_at, started_at, completed_at, attempts,
status, lease_until, lease_owner, next_attempt_at, last_error, destination,
correlation, idempotency`. Statuses: `pending|processing|succeeded|
retry_wait|failed|dead_letter|cancelled`. Unique `(source_id, tg_msg_id)`
enforces idempotency.

### source_settings / category_settings
Effective rule overrides (content types, duration, size, resolution,
keywords, caption mode/template, `inherit_rules`). Priority is
source > category > global.

### settings
Global flags and rules (prefix `rule.`), queue pause, feature toggles.

### source_pause
`source_id, paused_at, resume_at, reason`. Indefinite or timed pause,
distinct from archiving; expired pauses are cleared lazily.

### admin_audit
`ts, action, target, user_id, detail`. Audit trail for administrative
operations.

## Migrations

On startup `Database` reads `schema_version` and applies missing migrations
transactionally. v1->v2 renames `channels` to `sources`; v3 adds `archived`;
v4 adds the reliability tables; v5 adds monitoring indexes; v6 adds `operation_id` and
`delivered_msg_id` for the delivery state machine; v7 adds the content-management
layer (`posts`, `post_items`, `access`, `accounts`); v8 adds media metadata columns
and multi-account lifecycle; v9 adds the allow-list (`allowed_users`); v10 adds Topics
(`topics` table, `routing_mode`, `queue.delivered_dests`); v11 adds the `allow_text`
policy field; **v12 (3.12.0) adds the search columns** `posts.caption_l` and
`posts.file_names_l` (normalized, backfilled -- see below). Re-running is a no-op.
Before a destructive change take a consistent SQLite backup (see below) and test
on a copy.

### Search index (v12, 3.12.0)

Full partial-match search is served by two normalized TEXT columns on `posts`,
maintained by the application on every write (no triggers, no FTS):

- `caption_l` — `" ".join(caption.lower().split())` (Python `str.lower`,
  Unicode-aware; SQLite's `lower()`/`LIKE` case-folding is ASCII-only, which is
  exactly why the 3.11.x `LIKE` missed Cyrillic UPPERCASE queries);
- `file_names_l` — the same normalization applied to the space-joined
  `post_items.file_name` list (attached-file names became searchable).

Query semantics (`PostStore._where_posts` + `PostStore._search_order`):

- text `q` → `caption_l LIKE %q% OR file_names_l LIKE %q%` (normalized, so
  case- and whitespace-tolerant, mid-word fragments included);
- numeric `q` → the text match PLUS `CAST(origin_msg_id AS TEXT) LIKE %q%`
  (a PARTIAL post number matches: «1623» finds №41623);
- deterministic ranking: exact id (0) < exact caption (1) < caption prefix
  (2) < caption substring (3) < filename prefix (4) < filename substring (5)
  < number substring (6), tie-broken by `ts DESC, id DESC`. `count_posts` and
  `list_posts` share the same WHERE builder, so the count always equals the
  page it counts (the §8.1 invariant, extended to the new semantics).

Scale note: at the current scale (hundreds of posts, single-digit ms LIKE
scans) an FTS5 index is intentionally NOT used — FTS5 unicode61 cannot match
mid-word fragments and its trigram tokenization requires ≥3-character queries,
both of which the product requires. Revisit at 50k+ posts.

Rollback: both columns are additive — `ALTER TABLE posts DROP COLUMN caption_l;
ALTER TABLE posts DROP COLUMN file_names_l` reverts to pre-3.12.0 search (the
v11 code searched raw captions and ignores these columns); no data is lost.

## Backup / restore

Use the SQLite backup API rather than copying WAL files:

```bash
.venv/bin/python -c "import sqlite3,datetime; s=sqlite3.connect('data/data.db'); d='data/backup-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'.db'; b=sqlite3.connect(d); s.backup(b); b.close(); s.close(); print('backup:',d)"
```

Verify with `PRAGMA integrity_check`. The scheduled timer writes backups to
`/home/adelf/backups/tg-video`. `app/core/backup.py` exposes read-only
inspection (latest backup, integrity, free space) via `/api/backup`. Restore
is an explicit, confirmed, atomic operation (stop service -> replace
`data/data.db` -> start), never a single-tap UI action.
