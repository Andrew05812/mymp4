# 3.7.6 — Known Limitations

Stated honestly; separates what is confirmed from what is not.

1. **Owner bootstrap is a user action, not an agent action.** The production
   deploy (code + v6→v9 migration + `AUTH_REQUIRED=1`/`AUTH_MULTI_USER=1` + FFmpeg
   + cleanup) was **executed and verified** on 2026-12-07 over the user's own
   SSH. The one remaining step was the **owner setting their login password** in
   the Mini App — that requires the owner's own Telegram account, so an agent
   cannot perform it on their behalf. *Update (3.8.0 cycle): this has since been
   **completed** — a read-only check confirms `settings.auth.password_hash` is SET
   and an allowed user was added.* (Historically: until it was done, non-owner
   access was locked out — correct by design — and the owner could still reach the
   bootstrap screen.)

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

## Production log note (benign, not a defect)

On a **signal-initiated** shutdown (e.g. `systemctl restart`), the journal shows a
benign `asyncio.exceptions.CancelledError` traceback from the **Starlette lifespan's
`await receive()`**, logged as an `ERROR` by uvicorn. This is expected: when SIGTERM
arrives, the lifespan task blocked waiting for the shutdown message is cancelled. It
is **not** a fault — the shutdown is clean. Verified in production:
`received 15, stopping cleanly` → Telethon disconnects → `graceful shutdown complete`
→ (benign lifespan CancelledError) → systemd `Deactivated successfully` → new process
starts + re-authorizes. No action taken: there is no functional impact, and suppressing
it would require wrapping the FastAPI/Starlette lifespan in `try/except
CancelledError` (delicate, not worth a redeploy for log cosmetics). If it is ever a
nuisance, that is the place to look.
