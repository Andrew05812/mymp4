# mymp4 3.7.5 — Known Limitations & Honest Caveats

Real, understood constraints. None blocks the release; each is stated so the
operator is not surprised. "Mitigation" is what is done or recommended.

## 1. FFmpeg is not installed on GMKtec K12

- **Impact:** video **thumbnails / random-frame** generation is unavailable.
  Everything else (capture, forward, send, albums, auth, the allow-list, the
  Mini App data views) works normally.
- **Reality check:** production has run on 3.5.8 **without** FFmpeg and is healthy.
- **Now a documented prerequisite for the *full* feature.** `/api/state` reports
  `ffmpeg_available: false` and the Mini App shows a **visible amber warning**
  with the fix (`apt-get install -y ffmpeg`). `POST /api/posts/{id}/regenerate-frame`
  returns a clear 502 with an accurate "ffmpeg is not installed … install ffmpeg …"
  message (proven with the PATH stripped of ffmpeg in `test_375_ffmpeg.py`).
- **Mitigation:** install FFmpeg (Stage 2) to enable thumbnails.

## 2. Real Telegram API is not exercised in any test

- **Impact:** no automated test sends a real message to a real channel with a real
  account (a standing constraint: no test account is created, production sessions
  are not copied, real user chats are not used).
- **Mitigation:** the isolated transport (fake client, signed `initData`) drives the
  **real** `app.py` flow — including the browser E2E (`e2e_375_auth.py`, 18/18). The
  **Telethon API surface** is verified against the **exact production version
  (1.45.0)** in the Ubuntu container. A first live delivery after deploy should be
  watched (24–48h window).

## 3. Media is now access-gated — the trade-off is object-URL loading

- **Changed in 3.7.5:** `GET /api/frames/{name}` and `GET /api/posts/{id}/media`
  were public in ≤3.7.4 (a gap: media bytes were fetchable if you knew the
  `post_id`). They are **now behind the same gate as the data**. A known/stale
  media URL to an unauthorized account is refused (403) — proven by
  `test_375_allowlist.py::test_media_access_matrix` and `test_known_media_link_refused`.
- **Trade-off:** the browser cannot attach a custom header to `<img src>`, so the
  frontend loads each asset via an authorized `fetch` → object URL. Object URLs are
  **revoked when the posts view tears down** (a MutationObserver catches every close
  path) and the cache is LRU-capped (200), so they do not accumulate.
- **Residual:** the grant is 7 days; a *stale but unexpired* session can still fetch
  media until it is revoked or expires. This is the same trust window as the data
  itself (by design, media and data share one gate).

## 4. Access is owner-managed (two levels: identity + allow-list + password)

- **Model:** in the release profile, a user needs (a) a valid Telegram `initData`,
  (b) an entry in the owner's **allow-list**, and (c) a valid grant from the shared
  password. **Knowing the password alone is not enough** if the account is not
  authorized — the allow-list is checked *before* the password.
- **Residuals:**
  - The **password is still shared** among authorized users (it is the *second*
    factor, not the whole control). A leaked password lets an *already-authorized*
    account re-authenticate if its grant expired; it does **not** let a new,
    unauthorized account in.
  - The owner must **know the Telegram numeric id** of each person to authorize them
    (the "Доступ" tab adds by id). There is no in-app "pick from contacts" flow.
- **Mitigation:** revoke is immediate (allow-list row + grant both cleared);
  re-allow forces a re-login; the 10-level lockout (5 failures/level, up to 7 days)
  slows online guessing of the password.

## 5. Rollback is not guaranteed zero-loss if the app ran after the upgrade

- **Reality:** the v6→v9 migration is additive and proven row-for-row, but if the app
  processed traffic between upgrade and rollback it creates **new** data (queue
  events, posts, sent rows, an access grant, **allow-list rows**, the password).
  The **pre-upgrade** backup predates that.
- **Mitigation:** `ROLLBACK-PLAN.md` is **preserve-first** — a WAL-aware snapshot of
  the current v9 DB (old + new data, including `allowed_users`) is kept and
  verified *before* the restore (proven by `test_375_backup.py`), and a
  **forward-fix** is preferred over a hard restore whenever the code is fine. A
  re-forward snippet for the allow-list is included.

## 6. The `db_lock` serializes the auth endpoints (intentional)

- **Design:** the lockout fix holds `db_lock` for the duration of a password
  verify/reset (including the argon2/PBKDF2 hash, ~100–300 ms) so the failure
  counter is atomic. This **serializes** concurrent auth calls.
- **Residual:** a burst of concurrent logins is processed one at a time (bounded to a
  few hundred ms each). This also caps online brute-force to one hash per lock-hold.
- **Mitigation:** accepted — the auth endpoints are low-frequency (login/logout), and
  the bounded cost is only attacker-exploitable.

## 7. The Linux check is a container that mirrors production, not the GMKtec host itself

- **Reality:** `linux_compat.sh` runs on **Ubuntu 24.04** (same as GMKtec) with the
  exact production stack (Python 3.12, Telethon 1.45.0, FFmpeg) and the **real**
  `app.py`. The GMKtec host is **not** touched (read-only observation only).
- **Mitigation:** the container is the faithful proxy; the host deploy stages are
  read-only pre-flight + a fast-forward `git pull` + one `systemctl restart`, each
  with a verification gate.

## 8. `initData` freshness is time-bounded

- **Design:** Telegram `initData` is accepted only within `INIT_DATA_MAX_AGE_SECONDS`
  (default 3600 s). A client with a very skewed clock, or a very stale open tab, is
  rejected until it re-fetches.
- **Mitigation:** keep the server clock accurate (NTP); the Mini App re-signs on each
  open.

## 9. Production is three versions behind — the jump is covered, but not incremental

- **Reality:** production is 3.5.8; 3.6.x/3.7.0–3.7.4 were never deployed to it, so
  the single jump 3.5.8 → 3.7.5 (schema v6 → v9) is what actually runs. The v6→v9
  path is specifically tested at production scale, but the intermediate versions'
  changes ride along in one step.
- **Mitigation:** the migration test builds a **faithful v6** DB (the production
  shape) and migrates it — not a v7/v8 intermediate — which matches the real
  production path.

## 10. The allow-list and password live only in the DB

- **Reality:** `allowed_users` and the password hash exist only in `data/data.db`.
  If the DB is lost and no backup is available, the allow-list and the password are
  lost too (the owner can always set a **new** password, but the per-user
  allow-list would have to be re-added).
- **Mitigation:** the WAL-aware backup (Stage 1) includes these tables; the
  preserve-first snapshot on rollback does as well. Never treat the allow-list as
  disposable.
