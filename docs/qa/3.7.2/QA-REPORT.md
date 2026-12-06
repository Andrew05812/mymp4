# mymp4 3.7.2 — QA Report

**Iteration goal:** Integration, Acceptance & Production-Readiness. Audit everything
added in 3.7.0/3.7.1, fix the defects found, and verify the full user paths
(startup→work→restart, multi-account, all content types, real media, forward with
safe retry semantics, the full auth/lockout matrix, multi-user, and the UI at 7
viewports) — not just unit tests.

**Verification mode (by design):** no access to the GMKtec production server. All
verification runs locally on the user's Windows 10 machine against the **real**
`app.py` entrypoint and the **real** FastAPI app + frontend, with only the Telegram
transport replaced by a documented stand-in (the *isolated-transport* boundary).

---

## Verdict

**Production-readiness: READY within the isolated-transport boundary.**
Every acceptance scenario A–J passes with evidence. Two real defects were found and
fixed (one a **security bug**), the test suite grew from 238 → **248** passing tests,
and `ruff check app/` is clean. Remaining limitations are inherent to not having
production access (real Telegram network/transport) and are documented in
`KNOWN-LIMITATIONS.md` — none block the code from being correct.

---

## Test evidence

| Suite | Result | What it proves |
|---|---|---|
| `pytest tests/` (full) | **248 passed** | All unit + integration behavior |
| `tests/test_startup_shutdown.py` | 2 passed | Real `app.py` entrypoint: cold start → healthy, full auth matrix, **graceful shutdown** (`SVC_STOP` in DB + log), **restart recovery** on a migrated DB |
| `tests/test_372.py` | 6 passed | delivery classifier, media-cache race, album-frame rejection, auth owner-only default, multi-user allow/deny |
| `tests/test_372_multiuser.py` | 1 passed | Scenario H (two users, shared catalog, per-user revocation) on the real entrypoint |
| `tests/e2e/e2e_372.py` | **17/17 steps** | Albums 2/3/5/10, real media + cache, delivery_unknown, idempotency, 7-viewport screenshots |
| `tests/e2e/e2e_371.py` (regression) | **23/23 steps** | 3.7.1 scenarios still green after the fixture gained real-media + unstable-sink |
| `ruff check app/` | clean | Lint/typing of the production package |
| `ruff check` (new test files) | clean | New test files are lint-clean |

---

## Defects found and fixed (with root cause)

1. **Graceful shutdown was incomplete (real bug).** `app.py`'s shutdown path did not
   flush in-progress albums and did not stop secondary account clients. On a stop
   signal, pending albums (e.g. a half-captured 10-photo album) would be **lost**,
   and secondary Telegram clients would be orphaned.
   *Fix:* the `finally` block now calls `post_capture.flush_all()` (force-completes
   pending albums, discarding incomplete ones), then `account_manager.stop_all()`
   (stops non-primary clients), before disconnecting the primary. Proven by
   `test_startup_shutdown.py` (the stop is recorded and the log shows
   `graceful shutdown complete`).

2. **Media-cache download race (real bug).** Two concurrent requests for the same
   uncached `file_id` both saw the cache miss and both called
   `client.download_media`, so a post could be downloaded twice under load.
   *Fix:* a per-cache-key `asyncio.Lock` with double-checked locking (fast path
   stays outside the lock). Proven by `test_media_cache_concurrent_same_key`
   (exactly **1** download for 2 concurrent callers).

3. **Forward could return a misleading failure / retry semantics were ambiguous
   (real gap).** A forward that timed out (network) was treated the same as a
   definite Telegram business error. But on a timeout the post **may have been
   delivered** — auto-retrying would risk a **silent duplicate**.
   *Fix:* `_delivery_error_kind()` classifies the exception — definite Telegram
   business errors (FloodWait, ChatWriteForbidden, PeerIdInvalid, …) are safe to
   surface for retry, while timeouts/connection errors return
   `{"ok": false, "status": "delivery_unknown"}` with a Russian user-facing message
   that the result is unknown and to check the channel. Proven by E2E scenario E
   (a forward to the unstable sink returns `delivery_unknown`, and no duplicate is
   created).

4. **AUTH GATE BYPASS (security bug — most important find).** The app has *two*
   `auth_dep` closures. The one in `app/api/ops.py` correctly enforces the
   password gate (a valid WebApp signature is **not** enough; the user also needs a
   valid access grant). But the one in `app/api/__init__.py` — which gates
   `/api/state`, `/api/categories`, `/api/assign`, `/api/archive`, `/api/refresh` —
   only called `auth.verify()`. **Consequence:** a valid initData let a user read
   the entire catalog *without* the password, completely bypassing the gate — and
   in multi-user mode **any** trusted-bot user (no password) could read the catalog.
   *Fix:* the `__init__.py` gate now enforces `access.is_access_granted(uid)` exactly
   like the ops gate, when `AUTH_REQUIRED` is on. Proven by
   `test_372_multiuser.py` (a non-owner is 403 on `/api/state` until they verify the
   password).

5. **Frames test asserted the wrong band (test bug).** `pick_sample_time` samples a
   random frame in `[0.08, 0.92]` of the clip, but the 3.7.1 test asserted
   `[0.2, 0.8]` — too tight, so a legitimate pick near the low end intermittently
   failed. *Fix:* the test now asserts the actual documented invariant
   (`SAMPLE_LO`/`SAMPLE_HI`) against a deterministically passed duration, plus a
   dedicated test that re-generation produces a **new** frame (different pick).
   Verified stable across repeated runs.

---

## New/verified capabilities

- **Real media pipeline end-to-end:** the fixture's `download_media` now writes a
  **real, valid, renderable PNG** (distinct color per `file_id`), so the full path
  `file_id → download → on-disk cache → /media endpoint → browser render` is
  exercised for real. Screenshots show photos rendering as distinct images (not
  icons); text/link posts correctly show document/link icons.
- **Album capture at every size:** albums of 2/3/5/10 items each become **one**
  post with exactly N items, in order, each carrying a real `file_id`.
- **Multi-user (scenario H):** `AUTH_MULTI_USER` + the shared password gate. Two
  users both verify once and both get access to the **same** catalog; revoking one
  user does not affect the other. Opt-in, and it only relaxes the owner check when
  the password gate is active (safe-by-default).
- **Startup/shutdown lifecycle (scenario A):** the **real** `app.py` entrypoint
  (not the test harness) starts clean, runs the full auth matrix, shuts down
  gracefully (recording `SVC_STOP`), and **restarts** cleanly on the same migrated
  DB.

---

## Scenario matrix (A–J)

| # | Scenario | Result | Evidence |
|---|---|---|---|
| A | Startup/lifecycle (cold start, graceful stop, restart) | ✅ | `test_startup_shutdown.py` (real `app.py`) |
| B | Multi-account (switch, source reassignment) | ✅ | 3.7.1 unit + E2E (`PUT /api/sources/{id}/account`) |
| C | Content capture all types + albums 2/3/5/10 | ✅ | 3.7.1 E2E + 3.7.2 E2E (albums) |
| D | Media previews (real media, cache, album-frame rejection) | ✅ | 3.7.2 E2E |
| E | Forward custom + safe retry (delivery_unknown) | ✅ | 3.7.2 E2E |
| F | Queue/history + idempotency | ✅ | 3.7.1 + 3.7.2 E2E (J) |
| G | Media pipeline render in browser | ✅ | 3.7.2 E2E screenshots |
| H | Multi-user shared catalog + per-user revocation | ✅ | `test_372_multiuser.py` |
| I | UI/UX at 7 viewports | ✅ | screenshots 360/390/430/768/1024/1366/1920 |
| J | E2E acceptance of all scenarios | ✅ | `e2e_372.py` 17/17 + `e2e_371.py` 23/23 |

Screenshots: `posts-{360,390,430,768,1024,1366,1920}.png` (and `accounts-*.png`
≥768) in this directory.
