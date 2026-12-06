# mymp4 3.7.2 — Acceptance Checklist

Each item is **confirmed with evidence**, not assumed. "Confident" = passes with a
reproducible artifact (test, E2E step, or screenshot).

## A. Startup / lifecycle
- [x] Cold start on an empty state: migrations run, service is `healthy`, `telegram_connected=true` — `test_startup_shutdown::test_cold_start_auth_and_shutdown`
- [x] Graceful shutdown: pending albums flushed, secondary clients stopped, `SVC_STOP` recorded, `graceful shutdown complete` logged — same test
- [x] Restart on the same migrated DB recovers cleanly (no re-migration failure) — `test_startup_shutdown::test_restart_recovers`

## B. Multi-account
- [x] Switch account → new source set for that account; other accounts' sources not mixed — 3.7.1 unit/E2E
- [x] Source→account reassignment updates `source_id` in events/assign/posts atomically and survives reload — 3.7.1 E2E (`PUT /api/sources/{id}/account`)
- [x] Secondary clients are started/stopped by the account manager; on shutdown they are stopped — 3.7.1 + 3.7.2 shutdown fix

## C. Content capture (all types)
- [x] Single photo / video / document / text-only / link-only each captured exactly once — 3.7.1 E2E
- [x] Albums of **2, 3, 5, 10** items each → **one** post with exactly N items, in order, each with a real `file_id` — 3.7.2 E2E (scenario C)

## D. Media previews
- [x] `/media` serves a **real, renderable** image (PNG magic verified) — 3.7.2 E2E
- [x] Second request for the same item is a **disk-cache hit** (identical bytes, no re-download) — 3.7.2 E2E + `test_media_cache_concurrent_same_key`
- [x] Frame regeneration is **rejected for albums** (single-video only) — 3.7.2 E2E
- [x] Frames: real extraction + regenerate makes a *new* frame — `test_frames.py` (stable across runs)

## E. Forward (custom + safe retry)
- [x] Custom forward to a stable destination succeeds — 3.7.2 E2E
- [x] Forwarded caption == preview caption (**single renderer**, no drift) — 3.7.2 E2E
- [x] A timed-out forward returns `status=delivery_unknown` (never a silent duplicate) — 3.7.2 E2E

## F. Queue / history / idempotency
- [x] Operations are logged to history — 3.7.1 E2E
- [x] Re-delivering the **same** `(source, msg_id)` creates **no duplicate** — 3.7.2 E2E (J)

## G. UI rendering
- [x] Captured posts render in the source's post list; opening a post shows the preview with the real media URL — 3.7.1 + 3.7.2 E2E

## H. Multi-user
- [x] Two different Telegram users both verify the shared password → both get access — `test_372_multiuser`
- [x] Both see the **same** shared catalog — `test_372_multiuser`
- [x] Revoking one user does not affect the other; wrong password stays locked — `test_372_multiuser`
- [x] **Auth gate bypass fixed:** a valid initData without a grant is 403 on `/api/state` (previously 200) — `test_372_multiuser` + `test_372`

## I. UI/UX at 7 viewports
- [x] Screenshots captured at 360 / 390 / 430 / 768 / 1024 / 1366 / 1920 — `posts-*.png` (and `accounts-*.png` ≥768)

## J. Acceptance of all scenarios
- [x] E2E 3.7.2: **17/17** steps; E2E 3.7.1 regression: **23/23** steps

## Publication
- [x] `ruff check app/` clean; new test files lint-clean
- [x] Test suite: **248 passed** (was 238 in 3.7.1)
- [x] No secrets / runtime data in the diff (verified before commit)
- [x] Committed and pushed to `origin/main`
