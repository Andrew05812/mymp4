# mymp4 3.7.4 — Known Limitations & Honest Caveats

These are real, understood constraints. None blocks the release; each is stated so the
operator is not surprised. "Mitigation" is what is done or what is recommended.

## 1. FFmpeg is not installed on GMKtec K12

- **Impact:** video **thumbnails / random-frame** generation is unavailable. Everything
  else (capture, forward, send, albums, auth, the Mini App data views) works normally.
- **Reality check:** the production service has been running on 3.5.8 **without** FFmpeg
  and is healthy (`telegram_connected: true`) — the app does not require FFmpeg to run.
- **Mitigation:** `sudo apt-get install -y ffmpeg` (Stage 2) to enable the feature. Until
  then, `POST /api/posts/{id}/regenerate-frame` returns a clear 502 with an accurate
  "ffmpeg is not installed … install ffmpeg …" message, and the UI shows the type icon /
  falls back to a downloaded media thumbnail where possible.

## 2. Real Telegram API is not exercised in any test

- **Impact:** no automated test sends a real message to a real channel with a real
  account (a standing constraint: no test account is created, production sessions are not
  copied, real user chats are not used).
- **Mitigation:** the isolated transport (fake client) drives the full `app.py` flow; the
  **Telethon API surface** the app calls is verified against the **exact production
  version (1.45.0)** in the Ubuntu container (`linux_compat.sh`). A first live delivery
  after deploy should be watched (see the 24–48h window in the deployment plan).

## 3. Frame / media file endpoints are public (by design)

- **Design:** `GET /api/frames/{name}` and the video-frame path in
  `GET /api/posts/{id}/media` are public so the browser can load `<img>` / thumbnails
  without an auth header. They are guarded by `_safe_under` (containment + real-file) and
  an extension allow-list.
- **Residual:** the *media bytes* of a post are fetchable if someone knows its
  `post_id` (sequential) — the **data** (which posts exist, captions, catalog, queue)
  remains gated by the access grant.
- **Mitigation / decision:** this is the accepted trade-off for browser image loading. If
  the sources are private and the media is sensitive, consider serving media behind a
  short-lived signed URL instead of a public path (a future change, not in 3.7.4).

## 4. The password is the access control (owner shares it)

- **Design:** in the release profile (`AUTH_REQUIRED=1 + AUTH_MULTI_USER=1`), **any**
  Telegram user who knows the password can access the app. There is **no per-user
  allow-list** — the owner deliberately shares one password with trusted users and can
  revoke any individual user via `POST /api/auth/revoke`.
- **Residual:** it is a shared-secret model, not per-identity MFA. A leaked password
  grants access until reset (the owner can reset it at any time via the Mini App).
- **Mitigation:** reset the password to rotate it; revoke specific users; the lockout
  (5 failures → escalating 10 levels up to 7 days) slows online guessing.

## 5. Rollback is not guaranteed zero-loss if the app ran after the upgrade

- **Reality:** the v6→v8 migration is additive and proven row-for-row, but if the app
  processed traffic between upgrade and rollback, it creates **new** data (queue events,
  posts, sent rows, an access grant). The **pre-upgrade** backup predates that new data.
- **Mitigation:** `ROLLBACK-PLAN.md` is **preserve-first** — the post-upgrade v8 DB is
  kept aside before the restore, so new data is never destroyed, and a **forward-fix** is
  preferred over a hard restore whenever the code is fine.

## 6. The `db_lock` serializes the auth endpoints (intentional)

- **Design:** the lockout fix holds `db_lock` for the duration of a password
  verify/reset (including the argon2/PBKDF2 hash, ~100–300 ms) so the failure counter is
  atomic. This **serializes** concurrent auth calls.
- **Residual:** a burst of concurrent logins is processed one at a time (bounded to a few
  hundred ms each). This also caps online brute-force to one hash per lock-hold.
- **Mitigation:** accepted — the auth endpoints are low-frequency (login/logout), and the
  bounded cost is only attacker-exploitable.

## 7. The Linux check is a container that mirrors production, not the GMKtec host itself

- **Reality:** `linux_compat.sh` runs on **Ubuntu 24.04** (same as GMKtec) with the exact
  production stack (Python 3.12, Telethon 1.45.0, FFmpeg) and the **real** `app.py`. The
  GMKtec host is **not** touched (read-only observation only).
- **Mitigation:** the container is the faithful proxy; the deploy stages on the host are
  read-only pre-flight + a fast-forward `git pull` + one `systemctl restart`, each with
  a verification gate.

## 8. `initData` freshness is time-bounded

- **Design:** Telegram `initData` is accepted only within `INIT_DATA_MAX_AGE_SECONDS`
  (default 3600 s). A client with a very skewed clock, or a very stale open tab, is
  rejected until it re-fetches.
- **Mitigation:** keep the server clock accurate (NTP); the Mini App re-signs on each open.

## 9. Production is three versions behind — the jump is covered, but not incremental

- **Reality:** production is 3.5.8; 3.6.x/3.7.0–3.7.3 were never deployed to it, so the
  single jump 3.5.8 → 3.7.4 (schema v6 → v8) is what actually runs in production. The
  v6→v8 path is specifically tested at production scale, but the intermediate versions'
  changes ride along in one step.
- **Mitigation:** the migration test builds a **faithful v6** DB (the production shape)
  and migrates it — not a v7 intermediate — which matches the real production path.
