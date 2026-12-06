# mymp4 3.7.3 — QA Report

**Iteration goal:** *Complete Product, Real Telegram Integration, Linux Readiness &
Release Preparation.* Bring the app to a finished, visually consistent, technically
stable and genuinely working state that can be **safely deployed** to the GMKtec K12
server, which is currently **three versions behind** (3.5.8, schema v6, no FFmpeg).

**Verification mode (by design, unchanged from 3.7.2):** no code changes or tests run
on the GMKtec production server — it is read-only-observed. All verification runs
locally (Windows 11 + WSL2) against the **real** `app.py` entrypoint, the **real**
FastAPI app + frontend, and an **isolated Docker Ubuntu-24.04** environment that
mirrors production. Only the Telegram transport is replaced by a documented stand-in.

---

## Verdict

**Production-readiness: READY to deploy, with a mandatory pre-deploy step.**
The critical release path is now proven end-to-end: the **v6→v8 schema migration
preserves 100% of realistic production-scale data**, the **WAL-aware backup/restore**
round-trips with a passing `integrity_check`, the app **runs, migrates, serves, shuts
down gracefully on SIGTERM and restarts** on a real **Ubuntu 24.04 + Telethon 1.45.0
+ FFmpeg** container (the production stack), and the full **256-test suite + E2E 17/17
+ ruff** are green. The **one mandatory pre-deploy action** is installing FFmpeg on
the server (currently absent) — see `DEPLOYMENT-3.7.3.md`.

---

## What changed in 3.7.3

| Area | Change |
|---|---|
| **Branding (§1)** | `index.html`: `<title>mymp4</title>`, `<h1>mymp4</h1>`, real play-button SVG favicon, PWA `apple-mobile-web-app-title` + `theme-color`; export filenames `mymp4-sources.csv` / `mymp4-config.json`. Technical identifiers (`tgv-*` CSS, `tg-video.service`, log prefix) intentionally unchanged. |
| **Unified catalog + binding (§6)** | `/api/state` now merges **every configured source** from the DB with the live dialog cache; sources the primary client no longer sees appear with `live:false` (never hidden). New `PUT /api/sources/{channel_id}/account` for manual source→account binding (the dead `set_source_account` is now reachable). Frontend: `live:false` badge, per-source account badge (`👤 акк. #N`), and an account-picker dialog. |
| **Linux/Ubuntu 24.04 (§16, §24)** | `deploy/qa/linux_compat.sh` + `deploy/qa/Dockerfile.base`: a repeatable, faithful production-stack check. **12/12 pass** on Ubuntu 24.04 / Python 3.12.3 / Telethon 1.45.0 / FFmpeg 6.1.1. |
| **SIGTERM graceful shutdown (reliability)** | Fixed a real gap: on `SIGTERM`, `uvicorn` exited on its own **without running `main()`'s `finally` block**, so pending albums were not flushed, secondary account clients were not closed, and `SVC_STOP` was not recorded. `main()` now installs an in-process `SIGTERM`/`SIGINT` handler that resolves a stop future, so the full graceful-shutdown `finally` always runs. Verified on Linux. |
| **File-serving security (§18)** | `/api/frames/{name}` and the post-media frame path now use a `_safe_under()` containment guard (resolves the path and requires it to be a real file strictly inside its directory), blocking `../` traversal and symlink escapes on the public endpoints. |
| **Migration + backup test (§17)** | `tests/test_migration_upgrade.py`: builds a faithful **v6** DB at production scale (7 sources, 552 queue, 1744 events, 512 sent), migrates to v8, and asserts **every row survives**, all new tables/columns exist, the DB is functional, and a **WAL-aware online backup** restores to an equal, `integrity_check`-clean DB. |
| **Tests** | `tests/test_373.py` (6) + `tests/test_migration_upgrade.py` (2). Suite grew 248 → **256**. |

---

## Test evidence (with confidence level)

Results are separated by **what is actually being exercised** — per the iteration's
honesty rule, the fake transport is never called "real Telegram".

| # | Check | Result | Confidence level |
|---|---|---|---|
| 1 | `pytest tests/` (full) | **256 passed** | unit/integration, real `app` code, fake transport |
| 2 | `tests/test_startup_shutdown.py` | 2 passed | **real `app.py` entrypoint**, fake Telegram client |
| 3 | `tests/test_373.py` | 6 passed | catalog merge, binding, auth (unit/integration) |
| 4 | `tests/test_migration_upgrade.py` | 2 passed | **real v6→v8 migration + WAL backup/restore** (no network) |
| 5 | `tests/e2e/e2e_372.py` (regression) | **17/17** | real backend + real Chromium UI, isolated transport |
| 6 | `deploy/qa/linux_compat.sh` (Ubuntu 24.04) | **12/12** | **real `app.py` + real Telethon 1.45.0 + real FFmpeg** on the production OS |
| 7 | Telethon 1.45.0 API surface (container) | all methods present | **real Telethon 1.45.0** (production version) |
| 8 | `ruff check app/` | clean | static analysis |
| 9 | 7-viewport visual (390/1024 inspected) | no overflow, branding + §6 badges render | browser UI, isolated transport |

**Real Telegram API (production network): NOT exercised** — no test account / channel
was available in this iteration, and none was created (per the constraint). The
Telethon **API surface** the app calls is verified against the exact production
version (1.45.0) in the container, which is the strongest proxy available without a
live account.

---

## Defects found and fixed (with root cause)

1. **SIGTERM did not run the full graceful-shutdown path (real reliability bug).**
   `app.py` relied on `server_task`/`telegram_task` completing to reach the `finally`
   block. On a real `SIGTERM` (what `systemctl stop/restart` sends), `uvicorn` performed
   its own graceful shutdown **without** letting `main()` observe task completion, so the
   `finally` block (album flush, `account_manager.stop_all()`, `client.disconnect()`,
   `SVC_STOP`) was skipped. A half-captured album at shutdown time would be lost and
   secondary clients orphaned.
   *Fix:* an in-process `SIGTERM`/`SIGINT` handler resolves a stop future that is awaited
   alongside the tasks, guaranteeing the `finally` block runs. On Windows (where
   `loop.add_signal_handler` is unavailable) the existing fake-client-disconnect path in
   `test_startup_shutdown.py` still covers shutdown. Proven by the Linux container check
   (`SIGTERM -> graceful shutdown (flush + stop clients + SVC_STOP)`).

2. **Path traversal on public frame/media endpoints (real security hardening).**
   `/api/frames/{name}` served `Path(frame_dir) / name` with only an extension +
   existence check — a crafted `name` was not verified to stay inside `frame_dir`.
   *Fix:* `_safe_under()` resolves the candidate and requires it to be a real file
   strictly within the allowed directory; applied to the frame endpoint and the
   post-media frame path.

---

## Production gap (the one mandatory pre-deploy action)

**FFmpeg is not installed on GMKtec K12** (verified read-only). The random-frame
feature needs `ffmpeg`/`ffprobe`. The app degrades gracefully without it (frames
unavailable, everything else works), but to ship the full product it must be installed.
`DEPLOYMENT-3.7.3.md` makes this step explicit with verification.

The production `.env` lacks the new 3.7.x vars (`AUTH_REQUIRED`, etc.) — **all are
optional with safe defaults**, so no `.env` change is required for the upgrade.
