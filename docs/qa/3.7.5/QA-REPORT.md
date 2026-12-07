# mymp4 3.7.5 — QA Report

**Scope.** Final Security, Access Control & Deployment Gate — the concluding
iteration before production moves from 3.5.8. This release turns the single
shared-password model into a **two-level access control** (Telegram identity +
an owner-authorized allow-list) and **closes the public media gap**.

**Run environment.** Dev machine (Windows), `C:\Users\Andre\projects\mymp4`,
project venv, Docker Desktop + WSL2 for the Ubuntu 24.04 stack check, Playwright
+ Chromium 159 for the browser E2E. Production (GMKtec K12) was **read-only**
throughout.

## 1. Results at a glance

| Gate | Result |
|---|---|
| Unit + integration (`pytest tests/ --ignore=tests/e2e`) | **306 passed**, 0 failed |
| `ruff check app/` | clean |
| `ruff check tests/` | clean (new 3.7.5 test files) |
| JS syntax (`node --check` all `static/*.js` + inline HTML script) | clean |
| Browser E2E — hardened profile (`e2e_375_auth.py`) | **18/18** |
| Browser E2E — visual audit, both roles × 7 viewports (`e2e_375_visual.py`) | 21 screenshots |
| Linux / Ubuntu 24.04 stack (`linux_compat.sh`) | **12/12** |
| Production (GMKtec K12) | untouched (read-only verified at the end) |

## 2. What 3.7.5 changes (delta over 3.7.4)

1. **Allow-list access model.** New `allowed_users` table (schema v9). A user
   gets data access only when (a) their Telegram identity is valid, (b) they are
   **in the owner's allow-list**, and (c) they have a valid per-user grant from
   the shared password. **Knowing the password alone no longer grants access**
   to an account the owner has not authorized. The owner is always allowed and
   can never be locked out by the model.
2. **Protected media.** `GET /api/frames/{name}` and `GET /api/posts/{id}/media`
   are now behind the same access gate as every data endpoint. The frontend
   loads media via an authorized `fetch` → object URL (the browser cannot attach
   a custom header to `<img src>`); object URLs are revoked when the posts view
   tears down. A known/stale media URL to an unauthorized account is refused.
3. **Bootstrap through the Mini App.** When the gate is on but no password is
   set yet, the owner sees a *set-password* form (min 8 chars, confirm match);
   non-owners see an accurate "not set yet" notice. No more manual API call.
4. **Access management UI.** An owner-only "Доступ" tab: search, add by
   Telegram id, and per-user revoke / re-allow. Regular users do not see the
   tab at all.
5. **FFmpeg as a documented prerequisite.** `/api/state` reports
   `ffmpeg_available`; the Mini App shows a visible warning when it is absent.
   The app degrades gracefully (no thumbnails; everything else works).
6. **Schema v9** (additive): `allowed_users` table + supporting index.

## 3. The allow-list model (the release-critical path)

Gate order in `Access.verify`: **allow-list → lockout → password → grant**. A
user not in the list is rejected **before** the password is compared.

| Property | Proof |
|---|---|
| Owner is always allowed, cannot be added/revoked via the API | `test_375_allowlist.py::test_owner_always_allowed`, `test_owner_add_rejects_self_and_invalid` |
| Password alone (no allow-list row) gives **no** access | `test_375_allowlist.py::test_password_alone_gives_no_access` |
| add → the user can then authenticate + get a grant | `test_375_allowlist.py::test_add_then_grant` |
| Revoke blocks **immediately** (allow-list row + grant both killed) | `test_375_allowlist.py::test_revoke_is_immediate` |
| Re-allow does **not** restore a stale session (re-auth required) | `test_375_allowlist.py::test_reallow_does_not_restore` |
| Derived states (`owner/allowed/awaiting_first_login/blocked/revoked/not_allowed`) | `test_375_allowlist.py::test_derived_states` |
| Search + list (owner-gated) | `test_375_allowlist.py::test_list_users_and_search` |
| Non-owner **cannot** manage access (403) | `test_375_allowlist.py::test_non_owner_cannot_manage_access` |
| Revoke blocks **data and media** end-to-end | `test_375_allowlist.py::test_revoke_blocks_data_and_media` |
| Re-allow requires re-auth | `test_375_allowlist.py::test_reallow_requires_reauth` |
| **Media access matrix**: unauth / not-allowed / revoked / locked all refused | `test_375_allowlist.py::test_media_access_matrix` |
| A known media link does **not** grant access | `test_375_allowlist.py::test_known_media_link_refused` |
| Bad `initData` never crashes | `test_375_allowlist.py::test_bad_initdata_no_crash` |

## 4. Password auth (3.7.4 core, unchanged + hardened)

All 3.7.4 auth guarantees still hold (284 → now part of the 306). New:

- **§4.2 Unicode + whitespace passwords round-trip exactly** (Cyrillic, mixed,
  special chars, leading/trailing spaces): `test_password_auth.py::test_unicode_and_whitespace_password_roundtrip`
  (the backend hashes the exact string; a trimmed variant is rejected).
- **Owner-gated bootstrap / revoke / reset** via the API: `test_374_auth.py`
  (short password `422`, non-owner `403`, 10-level lockout atomic under 30
  parallel wrong attempts).

## 5. File-serving security (public endpoints)

`test_file_security_374.py` (now 13 tests): path traversal, nested `../`,
absolute paths, symlink file + symlinked-directory escape, directory/null-byte/
missing → all `404` (no bytes, no `500`). New for 3.7.5:

- **A frame/media endpoint without a valid `initData` is refused**
  (`test_frame_endpoint_http_unauthorized_blocked`, 401/403) — the public-gap
  closure from §6.

## 6. Migration + backup (release-critical)

- **`test_migration_upgrade.py`** (rewritten for v9): builds a **faithful v6**
  DB at production scale (7 sources, 552 queue, 1744 events, 512 sent, plus
  settings/categories/pauses/audit/archived) and migrates to v9, proving **every
  pre-existing row of every user table** survives (full per-column content
  compare, not just counts), FK-clean, idempotent, and that the new tables
  (`posts`, `post_items`, `access`, `access_attempts`, `accounts`,
  `allowed_users`) are present. A WAL-aware backup of the live (migrated) DB is
  point-in-time consistent, data-equal, and restorable through the app.
- **`test_375_backup.py`** (new, "preserve-first"): a WAL-aware snapshot of the
  live, already-migrated, in-use DB taken **before a rollback** preserves BOTH
  the pre-existing data AND the data created during the 3.7.x window
  (`posts`/`accounts`/`allowed_users`); it is a true point-in-time copy (a
  post-snapshot write is absent), `integrity_check`/`foreign_key_check` clean,
  and the snapshot is a standalone file that survives a move/restart away from
  the live WAL/SHM sidecars. This is the primitive the rollback plan depends on.

## 7. FFmpeg (GMKtec has none)

- `test_ffmpeg_degradation_374.py` (unit): the frame generator raises a clear,
  accurate "ffmpeg is not installed … install ffmpeg …" error (not a crash, not
  a misleading "clip too short"); probe is best-effort; the send path's caption
  render is FFmpeg-independent.
- `test_375_ffmpeg.py` (new, subprocess): with **every** ffmpeg/ffprobe directory
  stripped from the child `PATH` (simulating GMKtec K12), the app **starts**,
  serves health + state, `/api/state` reports `ffmpeg_available: false`, and the
  frame endpoint is a clean non-500 (404 for a missing post). Inverse check:
  `find_ffmpeg()` is truthy on a host that has it.
- The Mini App shows a visible amber warning when `ffmpeg_available` is false.

## 8. Route audit (access gating)

Every protected data endpoint uses the same `auth_dep` gate. The two media
endpoints (`/api/frames/{name}`, `/api/posts/{id}/media`) are **now on the gate**
(they were the public gap). The owner-gated access-management endpoints
(`/api/access/users*`) are behind `_require_owner` (they work even while the
owner's own grant is expired/locked, by design). `healthz`, `index`, `qa`, the
auth endpoints themselves, and the file-serving static paths are intentionally
public.

## 9. End-to-end (real browser, isolated transport)

`e2e_375_auth.py` — **18/18** — drives Chromium through the real Mini App UI
against the real FastAPI app + fake Telegram transport:

1. **Owner bootstrap**: opens the app, sees the *set-password* form, sets the
   password in the UI → screen dismissed; `/api/state` is 200 for the owner.
2. **Allow-list (UI)**: the owner's "Доступ" tab adds user 999000; the user is
   "awaiting first login".
3. **User auth (UI)**: that user sees the *password* form, media is 403 before
   they verify, they enter the password → authorized; `/api/state` 200 and the
   media is 200 (a real PNG served through the fake client).
4. **Revoke (UI)**: the owner revokes the user (the row flips to "revoked").
5. **User blocked (UI)**: the revoked user re-opens → the *accurate*
   "Доступ отозван. Обратитесь к владельцу." notice; `/api/state` 403; media 403.
6. **Media gate (HTTP)**: the same media URL is 200 for the owner, 403 for the
   revoked user.

`e2e_375_visual.py` — 21 screenshots — both the owner and a regular authorized
user at 320/375/414/768/1024/1280/1920 px (main feed), plus the owner's "Доступ"
tab at all widths. Confirmed visually: no layout overflow at 320 px; the
regular user's bottom bar has **no "Доступ" tab** (owner-only), the owner's does.

> **Honesty note:** the browser E2E uses a **fake Telegram transport** (signed
> `initData` against a fixture token). It proves the real UI flow, the real
> FastAPI access control, and the real media gating end-to-end; it does **not**
> send a real message to a real channel with a real account (a standing
> constraint). The real Telethon API surface is verified against the exact
> production version (1.45.0) in the Ubuntu container.

## 10. Linux / Ubuntu 24.04 production stack

`deploy/qa/linux_compat.sh` — **12/12** (Docker, Ubuntu 24.04, Python 3.12,
Telethon 1.45.0, real `app.py`, FFmpeg present): app start + health, SIGTERM
graceful shutdown + clean restart, frame generation with real FFmpeg, and the
migration/backup primitives on the production OS.

## 11. Secrets & hygiene

- No secrets in the diff or any new file; the only token in tests is the
  deliberate `fake:token` placeholder. `.env`, `session.session`, and DB
  contents are never read, printed, or committed.
- The schema migration is additive; `data/` runtime data is untouched.

## Sign-off

| Gate | Status |
|---|---|
| A. Pre-deploy (pytest/ruff/Linux) | PASS |
| B. Migration + backup (v6→v9, preserve-first) | PASS |
| C. Access control (allow-list, media, bootstrap) | PASS |
| D. File-serving security | PASS |
| E. FFmpeg degradation | PASS |
| F. Multi-account lifecycle | PASS |
| G. E2E + production stack | PASS |
| H. Secrets & hygiene | PASS |
