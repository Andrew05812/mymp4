# mymp4 3.7.4 — QA Report

**Iteration goal:** *Final Release Hardening & Production Configuration.* The
concluding technical preparation before taking production from **3.5.8** to the
current `main`. Focus: a **safe password-auth bootstrap** (no manual DB editing),
**concurrency-safe lockout accounting**, a strengthened **migration / WAL-backup /
file-security / FFmpeg** test suite, multi-account lifecycle coverage, and a complete
**production configuration + deployment + rollback** package for the hardened
release profile **`AUTH_REQUIRED=1 + AUTH_MULTI_USER=1`**.

**Verification mode (by design, unchanged from 3.7.2–3.7.3):** no code changes or
tests run on the GMKtec production server — it is read-only-observed. All
verification runs locally (Windows 11 + WSL2) against the **real** `app.py`
entrypoint, the **real** FastAPI app + frontend, and an **isolated Docker
Ubuntu-24.04** container that mirrors production. Only the Telegram transport is
replaced by a documented stand-in (the fake client); no real Telegram account or
channel is used or created.

---

## Verdict

**Production-readiness: READY to deploy.**
The release path is proven end-to-end. The upgrade is a **3-version, additive
v6→v8 migration** (no data dropped or rewritten) — now proven by a **full
row-by-row content comparison** (not just counts), a clean **`foreign_key_check`**,
and an **idempotency** re-open. The **WAL-aware backup/restore** is exercised through
the *app-level* helpers (the same code `POST /api/backup/*` calls), including a
genuinely WAL-aware safety snapshot and error cases. The **password-auth core**
(bootstrap, reset, revoke, 7-day grant, all lockout levels, and **atomic** failure
counting under parallel attempts) is tested through the **real `app.py`** under the
production profile. **FFmpeg absence degrades gracefully** with an accurate,
actionable message (relevant: GMKtec has no FFmpeg). The **284-test suite + E2E
17/17 + Linux 12/12 + ruff (app/ clean)** are all green.

The **two new admin capabilities** in this release:
- `POST /api/auth/set-password` — owner-gated password **bootstrap / reset** (the
  first password no longer requires hand-editing the DB).
- `POST /api/auth/revoke` — owner-gated **revocation** of a specific user's access.

---

## What changed in 3.7.4

| Area | Change |
|---|---|
| **Safe password bootstrap (§3.3)** | New `POST /api/auth/set-password` in `app/api/ops.py`. Gated by the owner's Telegram identity (valid `initData` with `user.id == OWNER_ID`), **not** by an existing access grant — so the owner can always set/reset the password, even while locked out. Enforces a ≥8-char floor at creation; clears any active lockout (a reset is a fresh start). Audits as `bootstrap` or `reset`. Returns `initialized` so the UI can tell first-setup from a reset. |
| **Owner revoke (§3.4/§4)** | New `POST /api/auth/revoke` (owner-gated, `{"user_id": …}`). A revoked user is blocked immediately and regains access by re-authenticating. No more DB editing to revoke a user. |
| **Concurrency-safe lockout (§3.5)** | The pre-3.7.4 `locked` wrapper erased the FastAPI signature (a latent bug) and only a few routes used it. Now: `locked()` uses `functools.wraps` (signature preserved → FastAPI param injection works through the wrapper), and `auth_verify` / `auth_status` / `auth_set_password` / `auth_revoke` all run under `db_lock`. The failure counter is therefore **atomic**: parallel wrong attempts cannot drop increments (proven by a concurrency test). Cost is bounded — the lock is held only for one argon2/PBKDF2 hash (~100–300 ms), which merely caps brute force to one hash per hold. |
| **FFmpeg graceful degradation (§9)** | `regenerate_frame` now checks for FFmpeg **first**, so a host without it (GMKtec) gets an accurate, actionable `ffmpeg is not installed … install ffmpeg …` message instead of a misleading `clip too short` (what a 0.0 best-effort probe surfaced). Frame generation remains on-demand; the capture/send/forward path never needs FFmpeg. |
| **Migration test (§6)** | `test_migration_upgrade.py` now does a **full row-by-row content comparison** of every pre-existing row in `queue`/`events`/`sources`/`sent`/`categories` (not just counts + first 200), a **`PRAGMA foreign_key_check`** (no orphans), an **idempotency** re-open (re-running migrations on an already-v8 DB changes nothing), and **varied** queue states. The WAL-backup test compares full content + FK-clean on the restored file. |
| **WAL backup/restore tests (§7)** | New `test_wal_backup_374.py` exercises the **app-level** `backup.create_backup` / `restore_plan` / `backup_info` helpers (the real `POST /api/backup/*` path): `create_backup` degrades cleanly when the script is absent; `restore_plan` validates a backup, produces operator steps + rollback, and its **safety snapshot is WAL-aware** (data committed to the WAL — not yet checkpointed — is present); error cases (missing file, corrupt file) return structured errors. |
| **File-security regression (§8)** | New `test_file_security_374.py` locks in the 3.7.3 `_safe_under` guard against `../`, nested `../`, absolute paths, **symlink file escape**, **symlinked-directory escape**, directories, null bytes, missing files — and proves through **raw HTTP** that the frame endpoint serves a normal frame (200) and leaks nothing (404, never the file, never a 500) on traversal / wrong extension. |
| **FFmpeg degradation tests (§9)** | New `test_ffmpeg_degradation_374.py` (5) simulates a host with no FFmpeg (`shutil.which` → None): the tool reports absent, `probe_duration` degrades best-effort (0.0, no crash), `extract_frame`/`regenerate_frame` raise clear catchable `FrameError`s, and the **caption render (the real send path) works with no FFmpeg at all**. |
| **Auth tests (§3, §12)** | New `test_374_auth.py` (6) drives the **real `app.py`** under `AUTH_REQUIRED=1 + AUTH_MULTI_USER=1`: bootstrap→verify→reset, non-owner rejection, revoke→re-auth, the **7-day grant**, and **atomic failure counting under 30 parallel wrong attempts** (counter lands on exactly 5 with an active lock). |
| **Tests total** | Suite grew 256 → **284** (+28 across the four new files; the migration test was strengthened in place). |

---

## Test evidence (by confidence level)

Per the honesty rule, results are separated by **what is actually being exercised**;
the fake transport is never called "real Telegram".

| # | Check | Result | Confidence level |
|---|---|---|---|
| 1 | `pytest tests/` (full, excl. Playwright E2E) | **284 passed** | unit/integration, real `app` code, fake transport |
| 2 | `tests/test_374_auth.py` | 6 passed | **real `app.py` subprocess**, production profile `AUTH_REQUIRED=1 + AUTH_MULTI_USER=1` |
| 3 | `tests/test_372_multiuser.py` | 1 passed | **real `app.py`**, two users, shared catalog, per-user revoke |
| 4 | `tests/test_account_manager.py` + `test_accounts.py` | 14 passed | multi-account lifecycle, connect/disconnect, **error isolation** (fake client) |
| 5 | `tests/test_migration_upgrade.py` | 2 passed | **real v6→v8 migration + full content compare + FK check + idempotency + WAL backup/restore** (no network) |
| 6 | `tests/test_wal_backup_374.py` | 5 passed | **app-level** backup/restore helpers; WAL-aware safety snapshot; error cases |
| 7 | `tests/test_file_security_374.py` | 12 passed | `_safe_under` guard (unit) + **raw HTTP** no-leak on the frame endpoint |
| 8 | `tests/test_ffmpeg_degradation_374.py` | 5 passed | frames module with **no FFmpeg**; send path is FFmpeg-independent |
| 9 | `tests/e2e/e2e_372.py` (regression) | **17/17** | real backend + real Chromium UI (7 viewports), isolated transport |
| 10 | `deploy/qa/linux_compat.sh` (Ubuntu 24.04) | **12/12** | **real `app.py` + real Telethon 1.45.0 + real FFmpeg** on the production OS; SIGTERM graceful shutdown + restart |
| 11 | Telethon 1.45.0 API surface (container) | all methods present | **real Telethon 1.45.0** (production version) |
| 12 | `ruff check app/` | clean | static analysis |

**Real Telegram API (production network): NOT exercised** — no test account /
channel was available and none was created (per the standing constraint). The
Telethon **API surface** the app calls is verified against the exact production
version (1.45.0) in the container, the strongest proxy available without a live
account.

---

## Defects found and fixed (with root cause)

1. **The `locked()` wrapper erased the FastAPI route signature (latent bug, would
   break any route it was applied to).** The 3.7.4 code first applied `@locked()` to
   the new auth endpoints; on the real `app.py` startup this raised
   `TypeError: locked() missing 1 required positional argument: 'fn'` because
   `locked` is a *plain* decorator (`def locked(fn)`) yet was invoked as `@locked()`.
   *Fix:* use `@locked` (no parens), and add `@functools.wraps(fn)` inside `locked`
   so the wrapper keeps the real signature and FastAPI can resolve the typed
   `body`/`header` parameters through it. Verified by starting the real `app.py` and
   hitting every new endpoint.

2. **Misleading FFmpeg-absent error.** On a host without FFmpeg (GMKtec), a
   `regenerate_frame` call surfaced `clip too short for a reliable frame` (the
   0.0 best-effort probe tripping `pick_sample_time`) instead of the real cause.
   *Fix:* `regenerate_frame` checks for FFmpeg first and raises an accurate,
   actionable message. Behavior is unchanged on hosts **with** FFmpeg.

No data-loss or security regressions were found; the migration, WAL-backup and
file-security paths are all proven lossless/safe by the strengthened tests.

---

## Production state (verified read-only, unchanged by this iteration)

| Item | Value |
|---|---|
| Repo on server | `/home/adelf/projects/tg-video` (commit `6a3ffb4` = 3.5.8) |
| systemd service | `tg-video.service` (active, `telegram_connected: true`) |
| SQLite | `data/data.db`, **schema v6** (→ **v8** on first 3.7.4 start; additive) |
| Data scale | sources 7, queue 562, events 1774, sent 519 |
| Telethon | 1.45.0 (matches `requirements.txt` — **no change needed**) |
| Python | 3.12.3 |
| **FFmpeg** | **NOT INSTALLED** (app degrades gracefully — see `KNOWN-LIMITATIONS.md`) |
| `.env` | has the required keys; `AUTH_REQUIRED`/`AUTH_MULTI_USER` absent (default **0** → auth off until explicitly activated) |

---

## Production gap / recommended hardening

The release **profile** is `AUTH_REQUIRED=1 + AUTH_MULTI_USER=1`. Production is
currently at the default (`AUTH_REQUIRED=0`, auth off). `DEPLOYMENT-3.7.4.md`
activates the profile in a **separate, reversible stage after** the code upgrade is
confirmed healthy, so the upgrade and the security activation are independently
verifiable and independently rollback-able. See also `PRODUCTION-CONFIGURATION.md`.
