# Rollback — 3.10.0

## Option A (recommended, data-safe, fastest): 3.9.0 code on the v10 schema

v10 is a **strict superset** of v9. The 3.9.0 code does not know about `topics`
or `queue.delivered_dests` and simply ignores them. So:

1. Pre-rollback: `sudo systemctl start tg-video-backup.service` (online WAL
   backup) → confirm `integrity_check`.
2. `git -C /home/adelf/projects/tg-video pull` the 3.9.0 ref, or
   `git checkout <3.9.0 code SHA>` on a clean tree (3.9.0 code = `0c0eb44`;
   3.9.0 doc head was `1958e0e` — deploy the **code** SHA, not a docs-only SHA).
3. `sudo systemctl restart tg-video.service`.
4. Verify: healthz ok, `telegram_connected:true`, schema still `10` (the v10
   table/column are simply unused by 3.9.0), delivery behaves exactly as 3.9.0.

No rows are deleted, no migration is reversed, no data is touched. This is the
normal "app version rollback" path.

## Option B (only if you want a clean slate): also drop the v10 additions

Run **only** if you specifically want the schema back to v9 (e.g. a clean
re-baseline). This **deletes the `topics` table** (and any Topics you created) —
it does **not** touch `posts`, `post_items`, `sent`, `queue` (the real data).

```sql
-- from the app venv python, on data/data.db, AFTER a verified backup:
DROP TABLE IF EXISTS topics;
ALTER TABLE queue DROP COLUMN delivered_dests;   -- SQLite ≥ 3.35
DELETE FROM settings WHERE key='routing_mode';
UPDATE meta SET value='9' WHERE key='schema_version';
```

`queue.delivered_dests` holds only per-task delivery markers (regenerated on
use), so dropping it loses nothing user-visible. `topics` holds only the operator's
Topic definitions. **`sent` / `posts` / history are untouched.**

## What rollback must NEVER do

- Delete or recreate `data/data.db`.
- Drop `posts`, `post_items`, `sent`, `queue`, `events`, `sources`, `categories`,
  `accounts`, or any auth table.
- Move/replace `data/session.session` or `.env`.
- Roll back by `git reset --hard` / force-push / history rewrite.

## Why Option A is safe

The v9→v10 migration added only:
- a new, self-contained `topics` table (no FKs into existing data), and
- a nullable `queue.delivered_dests` column.
Both are ignored by 3.9.0 code, so running 3.9.0 on a v10 schema is a no-op with
respect to delivery. Verified conceptually by the additive nature of the
migration and by the fact that the full 3.9.0-era test suite still passes on the
v10 schema.
