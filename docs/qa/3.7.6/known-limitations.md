# 3.7.6 — Known Limitations

Stated honestly; separates what is confirmed from what is not.

1. **Production was NOT deployed in this session.** The GMKtec K12 access tool
   (`mcp__server-mysw__*`) was unavailable, so no backup, FFmpeg install, code
   deploy, migration, or auth flip was executed on the server. The runbook in
   `deployment-report.md` is ready but **unexecuted**. Production is still on
   3.5.8 / schema v6 until that runbook is run.

2. **E2E used a fixture backend + fake Telegram transport.** Functional and
   browser scenarios (A–I, storage, adaptive) were verified against
   `fixture_app.py` with a stub transport. They prove the app's HTTP/UI layer and
   logic, **not** real Telegram capture, real delivery to a real channel, a real
   user account, or real FloodWait behavior. "Real Telegram" was never exercised.

3. **Disk `disk_free` is null on Windows.** `os.statvfs` is a POSIX API; the UI
   guards against `null`. On the Linux server it reports a real value.

4. **Fixture data-dir layout differs from production.** The fixture sets
   `frame_dir = <workdir>/frames` while the DB lives at `<workdir>/data/data.db`,
   so in the fixture the storage report's `db_bytes` reads 0 (it looks for the DB
   next to the frames dir). Production puts everything under `data/`, where it is
   consistent. This is a fixture quirk, not a production bug.

5. **`tests/` has pre-existing ruff import-order hints** (a few e2e scripts).
   Out of scope for 3.7.6; `app/` is clean, which is the enforced bar.

6. **Rollback caveat — new data.** If the app runs on v9 and captures new
   posts/queue rows before a rollback is needed, a plain restore of the pre-deploy
   backup would drop that new data. The runbook preserves the migrated DB first
   and reconciles the delta rather than doing a destructive rollback.
