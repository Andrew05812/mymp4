# mymp4 3.7.5 — Acceptance Checklist

A go / no-go gate for taking production to the 3.7.5 release profile. Every line
must be **true and evidenced** before sign-off. Evidence is read-only.

## A. Pre-deploy gate (dev machine)

| # | Check | Expected | Evidence |
|---|---|---|---|
| A1 | `pytest tests/ --ignore=tests/e2e -q` | **306 passed**, 0 failed | `QA-REPORT.md` §1 |
| A2 | `ruff check app/` (and `tests/`) | clean | `QA-REPORT.md` §1 |
| A3 | JS/HTML syntax (`node --check` all `static/*.js` + inline HTML) | clean | `QA-REPORT.md` §1 |
| A4 | `linux_compat.sh` (Ubuntu 24.04, real stack) | **12/12** incl. SIGTERM + restart | `QA-REPORT.md` §10 |
| A5 | Release commit on `origin/main` | short hash recorded | `git rev-parse --short HEAD` |

## B. Migration & data safety (release-critical)

| # | Check | Expected | Evidence |
|---|---|---|---|
| B1 | v6→v9 migration preserves **every** pre-existing row of **every** user table | per-column content compare equal (all 12 v6 tables, production scale) | `test_migration_upgrade.py` |
| B2 | No orphaned rows introduced | `PRAGMA foreign_key_check` → `[]` | `test_migration_upgrade.py` + Stage 5 |
| B3 | Migrations idempotent | re-open a v9 DB → no change, no error | `test_migration_upgrade.py` |
| B4 | `allowed_users` table + index present after migration | present | `test_migration_upgrade.py` + Stage 5 |
| B5 | WAL-aware backup is a consistent point-in-time snapshot | post-backup write absent; data-equal; `integrity ok`; FK-clean | `test_migration_upgrade.py` + `test_375_backup.py` |
| B6 | **Preserve-first**: a pre-rollback snapshot keeps old + new data | `posts`/`accounts`/`allowed_users` + pre-existing rows all present; standalone file | `test_375_backup.py::test_preserve_first_snapshot_keeps_old_and_new_data` |
| B7 | Restored snapshot opens through the app (idempotent) | data-equal, FK-clean | `test_375_backup.py` |

## C. Access control — the 3.7.5 core (release-blocking)

| # | Check | Expected | Evidence |
|---|---|---|---|
| C1 | Owner is always allowed; cannot be added/revoked via the API | owner passes; add/revoke of owner rejected | `test_375_allowlist.py` |
| C2 | **Password alone (no allow-list row) grants no access** | not-authorized before the password is even compared | `test_375_allowlist.py::test_password_alone_gives_no_access` |
| C3 | add → the user can authenticate + get a grant | allowed → verify → grant | `test_375_allowlist.py::test_add_then_grant` |
| C4 | Revoke blocks **data and media immediately** | 403 on data **and** media right after revoke | `test_375_allowlist.py::test_revoke_blocks_data_and_media` |
| C5 | Re-allow does **not** restore a stale session (re-auth required) | must re-enter the password | `test_375_allowlist.py::test_reallow_does_not_restore` |
| C6 | Non-owner **cannot** manage access (403) | add/list/revoke/allow all 403 for non-owner | `test_375_allowlist.py::test_non_owner_cannot_manage_access` |
| C7 | **Media is access-gated** (the 3.7.4 public gap is closed) | unauth / not-allowed / revoked / locked all 401/403 on media; a known media link does not grant access | `test_375_allowlist.py::test_media_access_matrix`, `test_known_media_link_refused` |
| C8 | Bootstrap is owner-gated + works from the **UI** | non-owner 403; owner UI set-password → authorized | `test_374_auth.py` + `e2e_375_auth.py` (step 1) |
| C9 | Short password rejected at creation (`< 8`) | 422 | `test_374_auth.py` |
| C10 | Password stored **hashed** (never plaintext) | hash present, plaintext absent | `test_374_auth.py` |
| C11 | Grant lasts **7 days**; 10-level lockout (1 min → 7 days), 5 failures/level, **atomic** | spec sequence; 30 parallel wrong attempts land exactly on 5 | `test_374_auth.py` + `test_password_auth.py` |
| C12 | Unicode + whitespace passwords round-trip **exactly** | Cyrillic/mixed/special/spaces verified; a trimmed variant rejected | `test_password_auth.py::test_unicode_and_whitespace_password_roundtrip` |
| C13 | Owner-gated revoke / reset while locked | reset works, lockout cleared | `test_374_auth.py` |

## D. File-serving security (public endpoints)

| # | Check | Expected | Evidence |
|---|---|---|---|
| D1 | `../` / nested / absolute path blocked | `_safe_under` → `None` → 404 | `test_file_security_374.py` |
| D2 | Symlink file **and** symlinked-directory escape blocked | resolve outside → `None` | `test_file_security_374.py` |
| D3 | Directory / null-byte / missing file not served | `None` | `test_file_security_374.py` |
| D4 | **Media/frame endpoint without a valid `initData` is refused** | 401/403 (no bytes) | `test_file_security_374.py::test_frame_endpoint_http_unauthorized_blocked` |
| D5 | Normal frame served; nothing leaked on traversal (raw HTTP) | 200 valid; 404 evil (no bytes, no 500) | `test_file_security_374.py` |

## E. FFmpeg (GMKtec has none)

| # | Check | Expected | Evidence |
|---|---|---|---|
| E1 | App starts + serves with **no FFmpeg** (PATH stripped) | health + state OK; `/api/state.ffmpeg_available == false` | `test_375_ffmpeg.py::test_app_starts_and_serves_without_ffmpeg` |
| E2 | Frame endpoint is a **clear non-500** without FFmpeg | 404 for a missing post; core generator message accurate | `test_375_ffmpeg.py` + `test_ffmpeg_degradation_374.py` |
| E3 | Caption render (the send path) is FFmpeg-independent | renders with `shutil.which → None` | `test_ffmpeg_degradation_374.py` |
| E4 | Frame generation works **with** FFmpeg (Linux container) | `DUR > 0`, valid frame | `linux_compat.sh` step 5 |
| E5 | Mini App shows a visible warning when FFmpeg is absent | amber banner when `ffmpeg_available == false` | `e2e_375_visual` + `ui-posts.js` `setFfmpegBanner` |

## F. Multi-account lifecycle

| # | Check | Expected | Evidence |
|---|---|---|---|
| F1 | connect / pause / resume / disconnect | correct status transitions | `test_account_manager.py` |
| F2 | Error isolation (one account's failure ≠ others) | `test_error_isolation` passes | `test_account_manager.py` |
| F3 | Primary client registration + status ordering | primary first | `test_account_manager.py` |

## G. End-to-end + production stack (real browser)

| # | Check | Expected | Evidence |
|---|---|---|---|
| G1 | **Browser E2E — hardened profile** | **18/18**: owner bootstrap (UI), owner adds user (UI), user auth (UI), revoke (UI), user blocked (UI), media 200 owner / 403 revoked | `e2e_375_auth.py` |
| G2 | **Visual audit, both roles × 7 viewports** | 21 screenshots; no overflow at 320px; "Доступ" tab present for owner, **absent** for a regular user | `e2e_375_visual.py` |
| G3 | Integration/readiness E2E (3.7.2 suite) still green | 17/17 (albums, single renderer, no-duplicate, media cache) | `e2e_372.py` |
| G4 | Linux/Ubuntu 24.04 production stack | **12/12** | `linux_compat.sh` |

## H. Secrets & hygiene

| # | Check | Expected | Evidence |
|---|---|---|---|
| H1 | No secrets in the diff / new files | secret scan clean; only `fake:token` (deliberate test placeholder) | secret scan at commit time |
| H2 | No new `.env` reads / hardcoded secrets in `app/` | none introduced | `git diff` review |
| H3 | `.env` / `session.session` / DB never committed | unchanged in the working tree; `.qa*` QA artifacts git-ignored | `git status` |
| H4 | Allow-list is **data**, never a secret | stored in the DB (`allowed_users`), backed up with the DB, never in `.env`/logs | `PRODUCTION-CONFIGURATION.md` |

## Sign-off

| Role | Name | Date | Result |
|---|---|---|---|
| DevOps (this run) | tg-video DevOps agent | 2026-12-03 | **PASS** — A–H green (see `QA-REPORT.md`) |
| Owner (production) | — | — | ___________ |

> **Go / No-go:** if **any** of A1–A5, B1–B7, or C1–C13 is not green, **do not
> deploy**. D–H are hardening/quality gates; a red there should be understood and
> documented, but the migration (B) and access-control (C) gates are
> release-blocking.
