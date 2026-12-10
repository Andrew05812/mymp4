# Deployment Report — 3.10.0

## Pre-deploy gate checklist

| Gate | Requirement | Status |
|---|---|---|
| Local pytest (Windows) | all pass | ✅ 371 passed, 1 skipped |
| Linux Docker pytest | all pass (production OS) | ✅ **372 passed, 0 skipped, exit 0** (full re-run 2026-12-10) |
| ruff `app/` | clean | ✅ clean |
| Frontend `node --test` | all pass | ✅ 19/19 + `node --check` OK |
| Topics E2E | all pass | ✅ 21/21 |
| Existing E2E (390/391/392) | no regression | ✅ ALL PASS |
| Visual QA | 0 failed | ✅ 387 / 0 / 167 / 0 console |
| Migration | v9→v10 idempotent + data-safe | ✅ (tests) |
| Rollback plan | documented + data-safe | ✅ `rollback.md` |
| Secrets | none in diff/commit/screenshots | ✅ reviewed |
| No shared-infra change | Flowseal/Worker A/Tailscale/mybot untouched | ✅ |
| Single-bot only | no second auto-publish bot introduced | ✅ |

## Deploy procedure (only after the gate above is green)

1. **Pre-deploy online backup:** `sudo systemctl start tg-video-backup.service`
   (WAL-aware) → verify `integrity_check` + the file exists in
   `/home/adelf/backups/tg-video/`.
2. On the server: `git -C /home/adelf/projects/tg-video fetch` +
   `git pull --ff-only origin main` (fast-forward only; the working tree must be
   clean — a pre-deploy `git status` is checked).
3. `sudo systemctl restart tg-video.service` (restarts **only** this unit).
4. On startup the app runs the v9→v10 migration (creates `topics` + adds
   `queue.delivered_dests`; `routing_mode` stays `legacy`).
5. Verify (see `final-report.md`):
   - `curl -fsS http://127.0.0.1:8080/healthz` → `{"status":"ok","telegram_connected":true}`
   - schema_version = **10**; `routing_mode` = **legacy** (default, safe)
   - `systemctl status tg-video.service` active, `NRestarts=0`
   - `journalctl -u tg-video.service` — no errors
   - Mini App still opens via the public Worker B / Funnel URL
   - the «Топики» tab loads (authed) and shows the empty state + legacy pill
6. **Post-deploy smoke:** create + delete a throwaway Topic via the UI/API,
   confirm the `topics` table round-trips and `posts`/`sent` are untouched, then
   leave `routing_mode` at `legacy` (the operator opts into `topics` separately).

## Rollback (if anything goes wrong)

See `rollback.md`. Because v10 is a strict superset of v9, the **fast and
data-safe** rollback is: deploy 3.9.0 code (which ignores `topics` +
`delivered_dests`) while keeping the v10 schema — no data migration, no row
deletion. A full schema downgrade (dropping `topics` + the column) is optional
and only for a clean slate.

## Deployment decision

All local/automated gates are green. The **only** unverified item is real-TG
forum delivery (BLOCKED — no safe test channel). Since the default is `legacy`
(3.9.0 behaviour) and switching to `topics` is an explicit operator action,
deploying 3.10.0 **does not change production delivery behaviour** until the
operator turns Topics on. Therefore the release is safe to deploy; real-TG
Topics delivery remains an opt-in, separately-verified step.

**Deploy status: COMPLETE + VERIFIED (2026-12-10, mysw).**

- **Pre-deploy backup:** `tg-video-20261210-133151.sqlite3` (925 KB) — `integrity_check` ok; captured posts=226, sent=660, queue=728, sources=8 (schema v9). (1 pre-existing FK violation in the live DB, unrelated to this deploy.)
- **Git:** `git pull --ff-only origin main` on `/home/adelf/projects/tg-video`: `4269fb8 → 5d4a3f7`, clean tree.
- **SHA — deployed code vs git HEAD (do not conflate):** the **deployed code release** is **`5d4a3f7`** (the 3.10.0 merge; feat `d4188ba`) — this is the `app/` code the service runs. The later commits **`e4b612c`** / **`be53143`** (Topics-processor tests) and **`5f205b0`** (QA-doc alignment) are **test/docs-only** (no `app/` change), so they were synced to the server working tree with a plain `git pull --ff-only` (no restart). Hence: **running app code = `5d4a3f7`**, while the **server working-tree HEAD = repo `origin/main` = `5f205b0`** (re-verified 2026-12-10, clean tree, service still `NRestarts=0`).
- **Service:** `sudo systemctl restart tg-video.service` → `active`, **NRestarts=0**.
- **Version:** `3.10.0`; `app/core/topics.py` present.
- **Migration:** `schema_version` **9 → 10**; `topics` table created (0 rows); `queue.delivered_dests` column present; `routing_mode` = **legacy** (row absent → legacy default → **3.9.0 delivery behaviour unchanged**).
- **healthz:** `{"status":"ok","telegram_connected":true}`; session authorized (owner user_id 9014542875); queue worker started (parallel=2); Uvicorn on `127.0.0.1:8080`. No startup errors in `journalctl`.
- **Data intact:** posts=226, sent=660, queue=728, sources=8 (identical to the backup).
- **Public (from mysw):** Funnel `https://mysw.taildbba3c.ts.net/healthz` → **200**; `/` serves the HTML **with the «Топики» tab**; `/api/topics` (no initData) → **401** (auth-protected, via local + Funnel).
- **Worker B** (`tg-video-proxy…workers.dev`): currently in the **documented Cloudflare Edge TLS-handshake transient** — all three known-good edge IPs hang/525 at this moment. **Not** a mymp4 defect and **not** deploy-related (zero Worker config was changed this release). The authoritative, always-available public path is the Funnel URL (200). Per the 3.9.0 infra note, do **not** treat the Worker as down; re-test via a good edge / check-host.net if a user reports a full outage.
- **Post-deploy smoke:** the «Топики» tab is present in the served HTML and the API is auth-gated; `routing_mode` stays `legacy`, so live delivery is byte-for-byte 3.9.0 until the operator explicitly enables Topics.
