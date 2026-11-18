# Database

Runtime database: `data/data.db` (SQLite, WAL mode). It stays on the mini
PC and is git-ignored. The schema is managed by `app/core/db.py` with
versioned, idempotent, transactional migrations.

## Schema version 2

### meta

```sql
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
```

Stores `schema_version` (currently `2`).

### categories

```sql
CREATE TABLE categories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    topic_id    INTEGER NOT NULL,
    min_seconds INTEGER NOT NULL DEFAULT 30
);
```

`topic_id` is a positive forum-topic integer in the destination supergroup.
`min_seconds` is the minimum video duration to forward (0-86400).

### sources

```sql
CREATE TABLE sources (
    channel_id  INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE
);
```

Stores the assignment of a channel/group (by marked Telegram ID) to a
category. `channel_id` is the marked peer id (e.g. `-100...` for channels
and megagroups, a plain negative number for small groups).

### sent

```sql
CREATE TABLE sent (
    chat_id INTEGER NOT NULL,
    msg_id  INTEGER NOT NULL,
    PRIMARY KEY(chat_id, msg_id)
);
```

Deduplication: a video message is inserted here only after a successful
forward, so a transient Telegram error does not permanently suppress it.

## Migrations

On startup, `Database` reads `schema_version` from `meta`. If it is below
the current version, it applies each migration transactionally and then
records the new version.

- **v1 -> v2**: the v1 `channels` table is renamed to `sources`, and the
  `meta` table is created with `schema_version = '2'`. Existing category
  assignments and dedup rows are preserved. Re-running migrations is a
  no-op.

## Backup / restore

Before any destructive schema change, take a consistent copy. Because WAL
mode is used, use the SQLite backup API rather than copying the file:

```bash
.venv/bin/python -c "import sqlite3,datetime; s=sqlite3.connect('data/data.db'); d='data/backup-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'.db'; b=sqlite3.connect(d); s.backup(b); b.close(); s.close(); print('backup:',d)"
```

Verify the backup by opening it read-only and running `PRAGMA integrity_check`.
To restore, stop the service, replace `data/data.db` with the backup, then
start the service again.

## Data lifecycle

- `categories` and `sources` hold the user's configuration.
- `sent` grows over time; it is the deduplication ledger.
- Never delete or recreate `data/data.db` as a troubleshooting step.
