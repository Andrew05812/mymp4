# 3.7.6 — Final Report

## What 3.7.6 delivered (local — DONE, verified, published)

**Committed + pushed:** 3.7.6 base code `7bfade9` (from `e161648` / 3.7.5). `origin/main`
is now `a99c5cc` (the 3.7.6 docs + the P2 SIGTERM fix), and production runs the app
code at `87b62a0` (see the P2 item below).

1. **P1 fix — caption-text search 500.** Root-caused (binding-count mismatch in
   `posts.list_for_source`) and fixed at the source; regression test added.
2. **Storage diagnostics + safe orphan cleanup (§9).** New `app/core/storage.py`,
   `GET /api/storage` + owner-only `POST /api/storage/clean`, "Хранилище" UI
   card, and self-pruning of `restore-safety-*` (the production 71-file leak).
   Orphan-only, idempotent, symlink-safe, never TTLs user media.
3. **P3 UX polish.** "недоступно" placeholder for missing media; tighter
   320px bottom-nav labels.
4. **P2 fix — SIGTERM handler threw on every restart** (found in the post-deploy
   soak). `_on_signal` was registered without the signal arg → `TypeError` on each
   restart, skipping the graceful-shutdown cleanup. Fixed (`add_signal_handler(sig,
   _on_signal, sig)`) + a POSIX regression test. Committed `87b62a0`.

## Verification (high confidence — reproduced this session)

- **pytest: 318 collected** — 317 pass on Windows + the POSIX-only SIGTERM
  regression test (skips on Windows; runs + passes on Linux/Docker, where the full
  318 pass).
- **ruff `app/`: clean.** New/edited files clean.
- **JS/HTML syntax:** `node --check` clean (all `static/ui-*.js` + inline blocks).
- **Linux/Ubuntu 24.04 (Docker): 12/12** — real `app.py`, v6→v9 migration, SIGTERM
  graceful shutdown, FFmpeg frames, Unicode path, Telethon 1.45.0 API surface.
- **Browser E2E (fixture):** functional **28/28**; storage clean flow; **9-width**
  adaptive with no overflow.
- **No secrets** in the diff; `.qa376/` excluded via `.gitignore`.

## Production release (GMKtec K12) — **EXECUTED & verified (2026-12-07)**

Server access was via the user's own key-based SSH over Tailscale
(`adelf@100.116.158.118:2222`); the `mcp__server-mysw__*` tool was unavailable.
Production now ends on **3.7.6**:

- **Phase A** — code `931da51` (3.7.6) deployed; **v6→v9** migrated on the live DB
  (additive, `integrity_check: ok`); data preserved (7 sources; queue 583→600;
  events 1837→1890 — only grew, no loss); `telegram_connected:true`; `GET /` → 200.
- **Phase B** — `AUTH_REQUIRED=1` + `AUTH_MULTI_USER=1`; unauthenticated API calls
  return **401**; owner password **pending bootstrap** (since completed — see below).
- **FFmpeg** `6.1.1-3ubuntu5` installed + working.
- **§9 cleanup** — `restore-safety-*` **80 → 5** files (9.4M → 600K) via the app's
  own symlink-safe `prune_restore_safety`; service stayed healthy.
- **Rollback** artifacts: `/home/adelf/backups/tg-video-3.7.6-20261207-170208`
  (verified restorable) + `.env.pre-auth` (config-only rollback).
- **P2 signal fix re-deployed** (`87b62a0`): found the SIGTERM handler throwing in
  the post-deploy soak; after redeploy + a second restart, restarts now log
  `received 15, stopping cleanly` → `graceful shutdown complete` with **0**
  TypeErrors (was 2 per restart). Production code is now `87b62a0` (== origin/main).

**One user action remained (now completed):** the **owner** opened the Mini App and
set their login password (bootstrap). *Verified read-only at the start of the 3.8.0
cycle: `settings.auth.password_hash` is **SET** and one allowed user has been
added.* The owner is always-allowed and reaches the bootstrap screen even with auth
on; a non-owner is locked out until authorized. This was a one-time action only the
owner's own Telegram account could perform — an agent cannot do it on the owner's
behalf. If anything misbehaves, restore `.env.pre-auth` + restart to return to
auth-off.

## Confidence separation

- **Confirmed (reproduced):** all local verification above; GitHub publish;
  **live production** deploy — service/health/schema/FFmpeg/auth-gate/cleanup all
  verified over SSH on the real box, including the v6→v9 migration on the live DB
  and `telegram_connected:true` against the real account (user_id 9014542875).
- **Not done by the agent (user action):** the owner setting their login password
  (bootstrap) — requires the owner's own Telegram account.

## State after this session

Production is on **3.7.6** (code `87b62a0` + schema v9 + auth-on), fully verified.
The single remaining step (the owner's one-time password bootstrap) has since been
**completed** (verified read-only in the 3.8.0 cycle).
