# 3.8.0 — Authorization & Security

Direction 3: verify the authorization/multi-user model + the security surface, and
fill real gaps. **Headline: the model that was built across 3.7.0–3.7.6 is already
strong and well-tested; this cycle verified it end-to-end, added a missing frontend
XSS regression test, and recorded the residual (low-severity) observations. No
P0/P1 security defect was found.**

## Verdict

- Authorization model is sound and correctly layered; the full user matrix (§6.2) is
  covered by tests and the production state was checked read-only.
- The main security surfaces (signature verification, lockout, media access,
  path/symlink traversal, SQL, CSRF, XSS) are all handled; the two that had **no
  dedicated test** (frontend XSS escaping) are now covered by a regression test.
- One low-severity observation (backup endpoints are access-gated, not owner-gated)
  is documented and assessed as acceptable (non-destructive, not public).

## The model (layered)

1. **Identity (initData signature).** `app/core/auth.py` validates the Telegram Mini
   App `initData` against the trusted bot token(s) with HMAC-SHA256:
   - secret key = `HMAC-SHA256("WebAppData", bot_token)` (Telegram's documented scheme);
   - **constant-time** comparison (`hmac.compare_digest`);
   - **freshness**: rejects `auth_date` older than `max_age` (default 3600 s) or in the
     future beyond a 30 s clock-skew tolerance;
   - owner mode (`enforce_owner`) requires `user.id == OWNER_ID`; multi-user mode still
     requires a valid signature (which is unforgeable without the bot token) and leaves
     per-user authorization to the password gate.
   A forged / expired / foreign-user / garbage payload is rejected (401/403) and never
   crashes the handler.
2. **Authorization (allow-list + password).** `app/core/password_auth.py`:
   - the **owner is implicit and always allowed** (can never be locked out);
   - every other user needs an `allowed_users` row with `status='allowed'`;
   - **a user not in the allow-list is rejected before the password is even compared**
     — so *knowing the password alone grants no access* to a non-allowed id;
   - password stored only as an **argon2id** hash (PBKDF2-HMAC-SHA256 250k fallback),
     verified in constant time; never logged, never plaintext;
   - a **7-day** grant is issued on success.
3. **Brute-force lockout.** A persisted, monotonically-escalating 10-level ladder
   (60 s → 7 days), one level per 5 consecutive wrong attempts; while locked, even the
   correct password is refused; a success resets the streak; the state lives in SQLite
   so it survives a restart and cannot be cleared by reopening / a new session.
4. **Revocation.** Revoke sets the grant `revoked=1` **immediately** (the access check
   is per-request, so it takes effect on the next request — there is no live session
   token to keep). Re-allow deliberately does **not** restore a stale grant: the user
   must re-authenticate fresh.
5. **Fail-closed.** If no password is configured, `verify` returns `invalid` (not
   "open") — the gate does not default to allow.

## Owner bootstrap (state verified)

- **Production (read-only):** `settings.auth.password_hash` is **SET** — the owner has
  completed the bootstrap, and one allowed user is present (`allowed_users` count 1).
  The owner is always-allowed and reaches the bootstrap/login screen even with
  `AUTH_REQUIRED=1`; a non-owner cannot bootstrap (the `set-password`/`revoke` ops are
  owner-gated by Telegram id).
- **Fixture (full lifecycle, via tests):** bootstrap + reset, non-owner cannot manage
  the password, short/empty password rejected at creation, password never stored
  plaintext, revoke + re-login — all covered (see matrix below).

## Full user matrix (§6.2) — scenario → expected → evidence

| Scenario | Expected | Evidence |
|---|---|---|
| Owner without password | Bootstrap access | `test_bootstrap_and_reset_via_api` |
| Owner after bootstrap | Full access | `test_bootstrap_and_reset_via_api` (+ owner implicit allow) |
| Allowed user, no password | No automatic access | `test_no_password_configured_fails_closed`, `test_password_alone_gives_no_access` |
| Allowed user, correct password | Access granted | `test_verify_correct_grants_7_days`, `test_add_then_grant` |
| User, wrong password | Denied (+ streak) | `test_no_lock_before_five_attempts` |
| Unknown Telegram id | Denied | `test_owner_always_allowed_nonowner_needs_list` |
| Revoked user | Access stops immediately | `test_revoke_is_immediate`, `test_revoke_blocks_data_and_media` |
| Admin op from a non-owner | 403 | `test_non_owner_cannot_manage_password_or_revoke`, `test_non_owner_cannot_manage_access` |
| Private media, unauthenticated | 401/403 | `test_media_access_matrix`, `test_known_media_link_by_unauthorized_is_refused`, `test_frame_endpoint_http_unauthorized_blocked` |
| Session after logout/revocation | Access stopped | `test_revoke_and_reauth_via_api`, `test_reallow_does_not_restore_stale_session` |

## Security checks (§6.3) — how each was verified

| Check | Result | How verified |
|---|---|---|
| CSRF | N/A | Auth is a **signed `X-Init-Data` header**, not a cookie session (no cookies are set anywhere in `app/`), so there is no cross-origin-request token to abuse. |
| XSS (frontend) | **Fixed the test gap** | Frontend consistently HTML-escapes user content (`esc()` in `ui-posts.js`, `tgvEsc()` in `ui-ops.js`) and uses `textContent` for dynamic text. Added `tests/ui-ops.test.mjs` regression: a `<script>`/`<img onerror>` title + category is rendered escaped (no raw executable tag survives). |
| SQL injection | Safe | All data goes through **parameterized** queries; the `f"…"` SQL strings interpolate only internal identifiers / `?`-placeholder counts, never user input. |
| Path traversal | Safe + tested | `_safe_under()` (resolve + strict-inside-base) guards the media/frame endpoints. 13 cases in `test_file_security_374.py` (`../`, nested `../`, absolute, null-byte, trailing `../`, wrong-ext, directory). |
| Symlink escape | Safe + tested | `Path.resolve()` follows symlinks, so a link pointing outside resolves outside the base and is rejected (`test_symlink_escape_blocked`, `test_symlinked_directory_escape_blocked`). |
| Direct media access | Safe | Media (`/api/posts/{id}/media`, `/api/frames/{name}`) is behind the auth gate and served with `Cache-Control: private, no-store` + `Referrer-Policy: no-referrer`; a known/leaked URL is useless (the frontend fetches it into a Blob URL). |
| Brute force | Safe | 10-level persisted lockout ladder (60 s→7 d), 5 failures/level; `test_full_progression_across_all_ten_levels`, `test_locked_blocks_even_correct_password`. |
| Lockout correctness | Safe | `test_lock_applied_on_fifth_attempt`, `test_success_resets_streak`, `test_success_after_max_lock_resets`, `test_change_password_clears_lockout`. |
| Race (counter) | Safe | The attempt counter is a serialized read-modify-write behind the DB lock: `test_concurrent_wrong_attempts_are_atomic`. |
| Revocation, active session | Safe | Per-request check + grant cleared on revoke; re-allow forces re-auth (`test_revoke_is_immediate`, `test_reallow_does_not_restore_stale_session`). |
| Admin-endpoint leaks | Safe | Owner-only ops (`set-password`, `revoke`, user management, `storage/clean`) are gated by `_require_owner` (Telegram-id == OWNER_ID), not just the UI. |
| Secret leakage | Safe | `.env`/session never read or printed in this cycle; no secret in the diff; password never logged/plaintext. |

## Residual observations (low severity — reported, assessed)

1. **Backup endpoints are access-gated, not owner-gated.** `GET /api/backup`,
   `POST /api/backup/create`, `POST /api/backup/restore` are behind `auth_dep` (any
   allowed user), while `storage/clean` and the user-management ops are owner-gated.
   **Assessment: acceptable** — `restore` returns the *operator commands* (the running
   app cannot swap its own open `data.db`, so nothing destructive happens in-process),
   and `create` only writes a backup file (non-destructive). No data loss or public
   exposure is reachable by a non-owner. Tightening `create`/`restore` to owner-only is
   a defensible defense-in-depth follow-up but is not a vulnerability, so it was left
   as-is (avoiding UX change for a non-issue, per the threat-model-first rule).
2. **Primary account row fields.** `accounts` row `id=1` (the primary) has
   `user_id=NULL`, `session_path=NULL`, `is_primary=0` because it rides the app's own
   session rather than a per-account one. Functionally correct (it is genuinely
   connected via `set_primary_client`), but the UI may not display the primary's real
   Telegram id / a "primary" marker. Tracked as a UX/polish item in `ux-audit.md`.

## What is test-verified vs. code-review-only

- **Test-verified:** the whole matrix above, the lockout ladder, revocation, media
  access, path/symlink traversal, SQL (parameterization by construction), and now
  frontend XSS escaping.
- **Code-review-only (no live exercise):** the initData HMAC against the *real* bot
  token in production (the fixture signs with a test token); a real network-level
  attack was not mounted (out of scope + would target the live service). These are
  standard, well-specified controls and were reviewed line-by-line.
