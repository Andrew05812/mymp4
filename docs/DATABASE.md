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
`delivered_msg_id` for the delivery state machine. Re-running is a no-op. Before a destructive change take a consistent SQLite backup (see
below) and test on a copy.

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
