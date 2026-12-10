# Reliability & Backups

## Backup compatibility

The existing backup pipeline (daily `tg-video-backup.timer` at 03:15 + manual +
pre-deploy) uses the **WAL-aware** SQLite online backup API. v10 adds a table +
a nullable column — both are captured by a standard backup. Verified by:

- `test_migration_upgrade::test_wal_aware_backup_restore_integrity`
- `test_375_backup::test_preserve_first_snapshot_keeps_old_and_new_data`

A v10 backup restores cleanly and re-opens through the app with
`PRAGMA foreign_key_check` clean and `schema_version` intact.

## Crash-safety of multi-destination delivery

`queue.delivered_dests` is **committed after each successful destination send**
(not only at the end). So if the process dies mid-delivery:

- Destinations already sent are recorded → on retry they are skipped (no dup).
- Destinations not yet sent are retried.
- The task returns to a retryable queue state (the existing queue lifecycle
  handles restart/reclaim).

Combined with the existing `sent` ledger (final success) and the queue's
`(source, msg)` idempotency, this gives exactly-once-per-destination delivery
across restarts, to the same degree as the single-destination path (the real-TG
"final ack" is still subject to Telegram's own at-least-once delivery, which is
why 3.9.0 has the `delivery_unknown`/verify flow — unchanged here).

## Monitoring

Topics add no new background worker. The queue monitor, event log, and
health check are unchanged. A stuck multi-destination send surfaces as a normal
queue retry / dead-letter, exactly like a single-destination failure today.

## No new timers, services, or daemons

Topics are pure application state + in-request processing. Nothing to schedule,
nothing to restart beyond `tg-video.service`.
