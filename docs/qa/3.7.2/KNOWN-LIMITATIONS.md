# mymp4 3.7.2 — Known Limitations

These are the honest boundaries of what was verified. None of them indicate a
product code defect; each is a consequence of the verification setup (no
production access) or an intentional design choice.

## 1. Telegram transport is a stand-in (isolated-transport boundary)
The app code path is 100% real (`app.py`, FastAPI, `PostCapture`, `AccountManager`,
forward/delivery, auth, DB, media cache). **Only the Telegram wire is faked** by a
documented Telethon stand-in (`qa_fake_client.py`, `tests/e2e/fixture_app.py`).
Therefore the following are **not** exercised against the real service:
- Real network reliability, latency, and real `FloodWait` timing.
- Real MTProxy (Flowseal) behavior and real account authentication/session
  handshake.
- Real `get_entity` resolution for arbitrary Telegram peers.
This is by design — the user has no production access for this iteration. The
stand-in is shaped to the exact surface the app uses, and the isolated-transport
boundary is asserted in the fixtures.

## 2. "Real media" = real renderable images, not real Telegram media bytes
The fixture's `download_media` writes a genuine, valid PNG (so the pipeline
`file_id → download → on-disk cache → /media → browser render` is real), but it is
**not** a real Telegram photo/video byte stream. Untested against the real
service: real `file_id` byte resolution, large-file/`download_file` chunking, real
H.264/HEVC video decoding, and exotic document MIME types.

## 3. `delivery_unknown` does not auto-retry (intentional)
When a forward fails with a timeout/connection error the app returns
`status=delivery_unknown` and does **not** auto-retry, because the post may already
have been delivered and auto-retrying would risk a silent duplicate. The user must
retry manually. This is the *safe* choice for a publishing tool; it is a deliberate
trade-off, not a defect.

## 4. All verification ran on Windows 10
Every test and E2E ran on the user's Windows 10 box (Playwright Chromium,
subprocess-launched `app.py`). The real `app.py` entrypoint was exercised (so the
production code path, migrations, and graceful shutdown are validated), but **not on
the actual GMKtec K12 / systemd / Linux environment**. Linux-specific concerns
(`systemctl` lifecycle, `/home/adelf/projects/tg-video` paths, cgroup limits) are
therefore not covered by this iteration's automated evidence.

## 5. In-app title still reads "tg-video"
The Mini App header displays **"tg-video"**, while the product name is **"mymp4"**.
This is a pre-existing branding inconsistency. It was **not** changed in 3.7.2
because renaming the visible product surface is a product decision, out of scope for
an integration/readiness pass. Recommended: align the in-app title (and the
`<title>` in `index.html`) to the product name in a dedicated branding change.

## 6. Multi-user relaxation is opt-in only
`AUTH_MULTI_USER` only relaxes the owner check **when** `AUTH_REQUIRED` is on. With
the password gate off, the app remains owner-only. This is safe-by-default, but note
that "multi-user" means *multiple users may log in with the shared password* — it is
not per-user credentials (there is one shared password, per-user access grants, and
per-user revocation).
