# Migration Report — schema v9 → v10

## What changes

The v10 migration (in `app/core/db.py::_migrate`, gated `if version < 10`) is a
small, **additive**, idempotent step:

1. `CREATE TABLE IF NOT EXISTS topics (…)` + `idx_topics_enabled` index
   (`schema_v5.TOPICS_SQL`).
2. `ALTER TABLE queue ADD COLUMN delivered_dests TEXT` (via `_ensure_column`,
   no-op if present) — the per-destination delivery log for multi-Topic sends.
3. Bump `meta.schema_version` to `10`.

**Deliberately NOT done:** no `INSERT` into `settings`. `get_routing_mode()`
returns `"legacy"` when the row is absent, so the migration never writes a
`settings` row. This keeps backup/snapshot **row comparisons stable** (the
`test_migration_upgrade` / `test_375_backup` snapshot tests compare every row;
a bookkeeping row would have broken them) and the mode only materialises once
the operator explicitly changes it.

## Idempotency

- `CREATE TABLE IF NOT EXISTS` — safe to re-run.
- `_ensure_column` — checks `PRAGMA table_info` before `ALTER`.
- Version bump uses `ON CONFLICT … DO UPDATE`.
- Re-opening an already-v10 DB is a no-op (asserted by
  `test_migration_upgrade` "re-opening the migrated DB changed data").

## Safety guarantees

- **No data loss, no column rename, no type change** to any existing table.
- `topics` starts empty → zero effect on existing behaviour.
- `queue.delivered_dests` starts NULL on existing rows → the legacy path
  (which never reads it) is unaffected; the topics path seeds it on first use.
- Foreign keys: `topics` has no FKs to other tables (self-contained) → no FK
  violations on insert/delete.
- WAL-aware: the migration runs under the same connection/WAL mode as the rest
  of the app.

## Verification

| Check | Evidence |
|---|---|
| v9 → v10 applies | `test_topics.py::test_migration_to_v10` |
| idempotent re-open | `test_topics.py::test_migration_idempotent` |
| v6 → current preserves all data (width-stable) | `test_migration_upgrade::test_v6_to_v9_upgrade_preserves_all_data` |
| WAL-aware backup/restore integrity | `test_migration_upgrade::test_wal_aware_backup_restore_integrity` |
| preserve-first keeps old+new data | `test_375_backup::test_preserve_first_snapshot_keeps_old_and_new_data` |
| `CURRENT_VERSION` now 10 | `test_db::test_current_version_recorded` |

All of these pass in the full 371-test run (Windows) and the Linux Docker run.

## Roll-forward / production

Production currently runs **schema v9 / app 3.9.0**. Deploying 3.10.0 runs the
v9→v10 migration automatically on startup (see `deployment-report.md`). A
pre-deploy WAL backup is taken first, so a rollback to v9-app-on-v10-schema is
safe (v10 is a strict superset of v9 — the extra table/column are simply unused
by the 3.9.0 code). See `rollback.md`.
