# mymp4 3.7.3 — Known Limitations

This iteration had **no access to the GMKtec production server for any non-read-only
action** and **no available real Telegram account/channel** to publish or connect to.
The following is what that means, precisely.

## What was NOT exercised against the live Telegram network

- **Real Telegram transport was not run.** No real login (QR or code), no real
  `iter_dialogs` scrape, no real send/forward/download over the network, and no real
  secondary-account `qr_login`. Per the constraints, **no account was created** and no
  real channel was published to.
- **Multi-account live binding** (actually pointing a source at a secondary *connected*
  account and watching it read) was verified at the **API + fake-transport** level, not
  against a live second Telegram session.
- **`auth_required` / password lockout against a live WebApp** was verified through the
  real backend + real browser UI on the isolated transport, not against the production
  `bot_token` over the public URL.

**What DOES stand in for it (and is strong):**
- The **exact production Telethon version (1.45.0)** is imported and its full API
  surface used by the app is confirmed present, and a real `TelegramClient` is
  constructed, in the **Ubuntu 24.04** container.
- Every user-facing path (albums, real media, forward + `delivery_unknown`, idempotency,
  the full auth matrix, multi-user, 7-viewport UI) passes on the **real `app.py`
  entrypoint + real FastAPI + real Chromium**, with only the network transport faked.

## Production environment

- **FFmpeg was not present** on the server at audit time. The app degrades gracefully
  (no frames) but the random-frame feature requires it. `DEPLOYMENT-3.7.3.md` makes
  the install a mandatory pre-deploy step. This is the **only** environment change the
  3.7.3 upgrade needs.
- The `.env` does not yet define the 3.7.x vars (`AUTH_REQUIRED`,
  `INIT_DATA_MAX_AGE_SECONDS`, extra bot tokens, owner allow-list). **All are optional
  with safe defaults**, so the upgrade works without touching `.env`; enable them later
  if/when multi-account or the password gate is switched on in production.

## Telethon version note

Local dev runs on **Telethon 1.46.0**; production (and `requirements.txt`) pin
**1.45.0**. All 3.7.3 code was validated against **1.45.0** in the container, so the
production version is the authoritative one for this release. No 1.46.0-only API is
used. Do **not** bump Telethon as part of this deploy.

## Release-scope notes (by design, not defects)

- This iteration **does not perform the production deploy** (per instructions): the
  release plan, migration proof, and checklist are prepared and ready, but the actual
  `git pull` / `systemctl restart` / migration on GMKtec is a separate, explicitly
  approved action.
- No new dependencies were added. `requirements.txt` is functionally unchanged
  (Telethon still pinned at 1.45.0).
