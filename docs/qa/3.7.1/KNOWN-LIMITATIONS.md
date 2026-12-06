# Known Limitations — mymp4 3.7.1

What is **explicitly not done** in this iteration, and why. Nothing here is a defect of the shipped logic; each is a deliberate boundary.

## Production deployment — NOT performed (by requirement)

The task is a **local** build + testing iteration with **no access to production**. No code was deployed to GMKtec K12, no `tg-video.service` was restarted, and no production DB migration was run. The v8 migration is **idempotent and forward-compatible**; applying it to production is a separate, user-authorized step. The running production instance continues to serve on the last deployed version.

## Telegram I/O is faked in the fixture (the documented transport boundary)

The E2E and API fixtures use a `FakeClient` that stands in for Telethon: `send_file` / `forward_messages` / `download_media` / `get_messages` / QR-login return controlled values and perform **no network I/O**. This is the only faked layer. What it means:

- **Real Telegram behavior** (live FloodWait timing, an actual QR login round-trip, real media byte streams, peer resolution against real Telegram) is **not** exercised in this run. It is covered by the unit/API logic tests written against the documented Telethon API, and must be confirmed on the next production deployment.
- **Thumbnails in the screenshots are content-type icon fallbacks** because the fixture cannot serve real Telegram media. In production the real `file_id`-based `GET /api/posts/{id}/media` endpoint serves the real asset (it downloads once and caches to disk). The `onerror` → icon fallback is the correct, non-breaking behavior when media is unavailable (offline, removed, or transport-isolated).

## Not faked, verified real

- A DB row with `status='active'` is **not** treated as a connected account. The live API reflects only genuinely connected + authorized clients (honest connected state).
- The captured posts, albums, accounts, lockout streaks and forward results in the E2E are produced by the **real** `PostCapture`, `AccountManager`, `post_capture`, `password_auth` and `post_render` code paths — only the network layer is a stand-in.

## Frames

- Frame generation is **single-video only** (never for albums) — by requirement.
- `test_real_extract_and_regenerate` (an ffmpeg integration test) was **flaky** on this machine: ffprobe occasionally returns a short duration for a freshly-written `testsrc` clip, so a hard-coded midpoint band `[0.8, 7.25]` was violated intermittently (2/3 pass). The assertion was made **relative to the actually-probed duration** (`0.2·dur ≤ t ≤ 0.8·dur`), which is robust to ffmpeg duration rounding. It is still run locally and skipped in CI (integration test).

## UI media playback

- Video/audio playback in the preview uses the real media URL; in the isolated transport the `<video>`/`<audio>` element shows a poster/icon when bytes are unavailable. The **frames** (still images) are the primary preview media and are the reliable path.

## Multi-account

- Secondary accounts connect through an injectable `client_factory` (in production, `app.py` binds the real Telethon factory). The primary account uses the app's main long-lived client. The `mysw_bot` repository (separate) was **not** modified in this iteration.
