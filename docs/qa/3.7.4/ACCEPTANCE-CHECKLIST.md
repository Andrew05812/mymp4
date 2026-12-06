# mymp4 3.7.4 — Acceptance Checklist

A go / no-go gate for taking production to the 3.7.4 release profile. Every line must be
**true and evidenced** before sign-off. "Expected" values are what a healthy deployment
shows; the evidence column says how to confirm it (read-only).

## A. Pre-deploy gate (dev machine)

| # | Check | Expected | Evidence |
|---|---|---|---|
| A1 | `pytest tests/ -q` | **284 passed**, 0 failed | `QA-REPORT.md` (run at Stage 0) |
| A2 | `ruff check app/` | clean | `QA-REPORT.md` |
| A3 | `linux_compat.sh` (Ubuntu 24.04) | **12 passed, 0 failed** | Docker run at Stage 0 |
| A4 | Release commit on `origin/main` | short hash recorded | `git rev-parse --short HEAD` |

## B. Migration & data safety (the release-critical path)

| # | Check | Expected | Evidence |
|---|---|---|---|
| B1 | v6→v8 migration preserves **every** pre-existing row | row-for-row equal (queue/events/sources/sent/categories) | `test_migration_upgrade.py` (full content compare) |
| B2 | No orphaned rows introduced by migration | `PRAGMA foreign_key_check` → `[]` | `test_migration_upgrade.py` + Stage 5 |
| B3 | Migrations are idempotent | re-open a v8 DB → no change, no error | `test_migration_upgrade.py` (idempotency step) |
| B4 | WAL-aware backup is a consistent snapshot | post-backup write **absent**; content byte-equal; `integrity_check: ok`; FK-clean | `test_migration_upgrade.py` + `test_wal_backup_374.py` |
| B5 | Restored backup opens through the app | `Database(backup)` runs, data-equal | `test_migration_upgrade.py` (restore step) |

## C. Password auth (the 3.7.4 core, production profile)

| # | Check | Expected | Evidence |
|---|---|---|---|
| C1 | First password is set through the **API** (no DB editing) | `POST /api/auth/set-password` (owner identity) → `initialized: true` | `test_374_auth.py` (real `app.py`) |
| C2 | Non-owner **cannot** set/reset password | `403`; password stays unconfigured | `test_374_auth.py` |
| C3 | Non-owner **cannot** revoke anyone | `403` | `test_374_auth.py` |
| C4 | Short password rejected at creation | `< 8` chars → `422` | `test_374_auth.py` |
| C5 | Password stored **hashed** (never plaintext) | `auth.password_hash` present, plaintext absent | `test_374_auth.py` |
| C6 | Grant lasts **7 days** | `expires_at - now ≈ 7*86400` | `test_374_auth.py` + `password_auth.ACCESS_DAYS` |
| C7 | All **10 lockout levels** (1 min → 7 days), 5 failures/level | sequence matches spec; restart-persisted | `test_password_auth.py` (full progression) |
| C8 | Failure counting is **atomic** under concurrency | 30 parallel wrong attempts → counter lands on exactly 5 with an active lock | `test_374_auth.py` |
| C9 | Owner can **reset** while locked; lockout cleared | reset works, old password rejected | `test_374_auth.py` |
| C10 | Revoke blocks a user **immediately**; re-auth restores | `403` after revoke, `200` after re-login | `test_374_auth.py` |
| C11 | Every protected data endpoint uses the same gate; no bypass | 60 routes on `auth_dep`; 8 intentionally public (healthz/index/auth/file-serving) | `QA-REPORT.md` §4 audit |
| C12 | Multi-user (two users) share the catalog, per-user revoke works | shared catalog; revoke one, other unaffected | `test_372_multiuser.py` + `test_374_auth.py` |

## D. File-serving security (public endpoints)

| # | Check | Expected | Evidence |
|---|---|---|---|
| D1 | `../` / nested `../` / absolute path blocked | `_safe_under` → `None` → `404` | `test_file_security_374.py` |
| D2 | Symlink **file** escape blocked | resolves outside → `None` | `test_file_security_374.py` |
| D3 | Symlinked-**directory** escape blocked | resolves outside → `None` | `test_file_security_374.py` |
| D4 | Directory / null-byte / missing file → not served | `None` | `test_file_security_374.py` |
| D5 | Normal frame served; nothing leaked on traversal (raw HTTP) | `200` for valid; `404` (no file bytes, no `500`) for evil paths | `test_file_security_374.py` |

## E. FFmpeg graceful degradation (GMKtec has no FFmpeg)

| # | Check | Expected | Evidence |
|---|---|---|---|
| E1 | App starts + sends with **no FFmpeg** | no crash; FFmpeg only needed for on-demand frames | `test_ffmpeg_degradation_374.py` + code review |
| E2 | Frame regen without FFmpeg → clear, actionable error | `ffmpeg is not installed … install ffmpeg …` (not "clip too short") | `test_ffmpeg_degradation_374.py` |
| E3 | Caption render (the send path) is FFmpeg-independent | renders with `shutil.which → None` | `test_ffmpeg_degradation_374.py` |
| E4 | Frame generation works **with** FFmpeg (Linux container) | `DUR > 0`, valid frame, `GOOD True` | `linux_compat.sh` step 5 |

## F. Multi-account lifecycle

| # | Check | Expected | Evidence |
|---|---|---|---|
| F1 | connect / pause / resume / disconnect lifecycle | correct status transitions | `test_account_manager.py` |
| F2 | **Error isolation** — one account's failure doesn't take down the others | `test_error_isolation` passes | `test_account_manager.py` |
| F3 | Primary client registration + status ordering | primary first in `status_all` | `test_account_manager.py` |

## G. End-to-end + production stack

| # | Check | Expected | Evidence |
|---|---|---|---|
| G1 | E2E (real backend + Chromium) | **17/17** (albums, single renderer, no-duplicate, media cache, 7-viewport visual) | `tests/e2e/e2e_372.py` |
| G2 | Linux/Ubuntu 24.04 (real `app.py` + Telethon 1.45.0 + FFmpeg) | **12/12** incl. SIGTERM graceful shutdown + restart | `linux_compat.sh` |

## H. Secrets & hygiene

| # | Check | Expected | Evidence |
|---|---|---|---|
| H1 | No secrets in the diff / new files | secret scan clean; only `fake:token` (deliberate test placeholder) | secret scan at commit time |
| H2 | No new `.env` reads / hardcoded secrets in `app/` | none introduced | `git diff` review |
| H3 | `.env` / `session.session` / DB never committed | unchanged in the working tree | `git status` |

## Sign-off

| Role | Name | Date | Result |
|---|---|---|---|
| DevOps (this run) | tg-video DevOps agent | 2026-12-03 | **PASS** — A–H green (see `QA-REPORT.md`) |
| Owner (production) | — | — | ___________ |

> **Go / No-go:** if **any** of A1–A3, B1–B5, or C1–C12 is not green, **do not deploy**.
> D–H are hardening/quality gates; a red there should be understood and documented, but
> the migration (B) and auth (C) gates are release-blocking.
