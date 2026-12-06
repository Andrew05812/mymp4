# QA Report — mymp4 3.7.1

**Date:** 2026-12-06
**Environment:** local Windows machine, Python 3.12 venv, Chromium (Playwright), Docker/WSL2 (Postgres fixture), ffmpeg (frames). **No production access — none of the tests, fixture or deployment touches GMKtec K12.**
**Verification stack:** real `app.api.build_app` + real frontend in Chromium against a fixture whose **only faked part is Telegram I/O** (the documented transport boundary).

## Scope

Full product-completion iteration: posts integrated with the real message flow, real multi-account, complete user-facing features, reliability, end-to-end verification.

## Test results

| Suite | Result |
|---|---|
| Unit + API (pytest) | **238 passed, 0 failed** |
| ruff `app/` | **clean** (all checks passed) |
| E2E 3.7.1 (Playwright + real API) | **23/23 passed** (`e2e_371.json`) |
| Frames (ffmpeg integration, local) | passing (flake fixed — see KNOWN-LIMITATIONS) |
| Production deployment | **NOT performed** (by requirement — local build + testing only) |

The 238 tests include the new modules: `test_capture.py` (8), `test_account_manager.py` (8), rewritten `test_password_auth.py` (13, 5-fail-per-level), extended `test_api_370.py` (forward custom caption + media endpoint), and the v8 migration.

## E2E scenarios (all passed)

| ID | Scenario | Verified |
|---|---|---|
| A | Post capture | An injected photo message becomes a post in the library with a real `file_id` |
| B | Multi-account | add → connect (real client lifecycle) → live `connected` → pause reflected in the live list → remove leaves the primary account intact |
| C | Album capture | 3 grouped items become **one** album post with 3 items in order, each with a `file_id` |
| D | Auth lockout | 4 wrong attempts → not locked; 5th → **locked**; the correct password is **blocked while locked** (no bypass) |
| E | Forward with description | a custom-forwarded post's sent caption **equals the preview caption** (single renderer) |
| F | Preview / editor / real media | the post preview opens; the real media endpoint serves asset bytes |
| G | Navigation | a captured post renders in the source's list; history → post → source path |

## Visual QA

Screenshots at all 7 required viewports (**360 / 390 / 430 / 768 / 1024 / 1366 / 1920**) in `posts-*.png` in this directory. The post list, sources, accounts and modals render without overflow or broken layout at every width. Thumbnails fall back to content-type icons in the **isolated transport** (no real Telegram media available in the fixture) — in production the real `file_id`-based media endpoint serves real thumbnails.

## What was built (summary)

- **Posts ↔ real message flow** (`app/core/capture.py`): every incoming message (photo, video, album, doc, link, text) is captured; albums are buffered by `grouped_id` with a settling window and stored as one post; real `file_id`/`file_name`/`file_size` are extracted per item.
- **Real multi-account** (`app/core/account_manager.py`): per-account Telethon clients (connect / QR-login / pause / resume / disconnect), error isolation, honest `connected` state, primary-client routing. Live API endpoints (`/api/accounts/live`, `connect`, `login`, `disconnect`).
- **Forward with a custom description** (`ops._forward_custom`): re-sends with the caption rendered by the **same** `post_render.render_post_caption` used by the preview (single renderer).
- **Frame generation** (single videos only; existing `post_frames`), **description editor** (keep/replace), **real media endpoint** (`/api/posts/{id}/media`) with a disk cache.
- **Auth lockout 5-fail-per-level** (`app/core/password_auth.py`): 10 levels, 1 min → 7 days, stored in SQLite, survives restart.
- **Migration v8** (`file_id`/`file_name`/`file_size` on `post_items`; `is_primary`/`last_error`/`last_connected` on `accounts`), idempotent.

## Honest boundaries (not faked)

- Telegram I/O is faked in the fixture; **real Telegram behavior** (FloodWait timing, real QR login, real media downloads) is verified by the existing unit/API logic tests against the documented Telethon API, not by hitting the network in this run.
- A DB row with `status='active'` is **not** treated as connected; the live API reflects only genuinely connected, authorized clients.
- The captured-post thumbnails in the screenshots are icon fallbacks **by design** in the isolated transport.

See `ACCEPTANCE-CHECKLIST.md` (mapped to the acceptance criteria) and `KNOWN-LIMITATIONS.md` (what is explicitly **not** done and why).
