# 3.7.6 — Final Report

## What 3.7.6 delivered (local — DONE, verified, published)

**Committed + pushed:** `7bfade9` on `origin/main` (from `e161648` / 3.7.5).

1. **P1 fix — caption-text search 500.** Root-caused (binding-count mismatch in
   `posts.list_for_source`) and fixed at the source; regression test added.
2. **Storage diagnostics + safe orphan cleanup (§9).** New `app/core/storage.py`,
   `GET /api/storage` + owner-only `POST /api/storage/clean`, "Хранилище" UI
   card, and self-pruning of `restore-safety-*` (the production 71-file leak).
   Orphan-only, idempotent, symlink-safe, never TTLs user media.
3. **P3 UX polish.** "недоступно" placeholder for missing media; tighter
   320px bottom-nav labels.

## Verification (high confidence — reproduced this session)

- **pytest: 317 passed** (306 + 10 storage + 1 q-search regression).
- **ruff `app/`: clean.** New/edited files clean.
- **JS/HTML syntax:** `node --check` clean (all `static/ui-*.js` + inline blocks).
- **Linux/Ubuntu 24.04 (Docker): 12/12** — real `app.py`, v6→v9 migration, SIGTERM
  graceful shutdown, FFmpeg frames, Unicode path, Telethon 1.45.0 API surface.
- **Browser E2E (fixture):** functional **28/28**; storage clean flow; **9-width**
  adaptive with no overflow.
- **No secrets** in the diff; `.qa376/` excluded via `.gitignore`.

## Production release (GMKtec K12) — PREPARED, NOT EXECUTED

**Blocked** this session: the server access tool was unavailable, so nothing was
changed on the server. A complete, gated, copy-paste **runbook** is in
`deployment-report.md`:
pre-deploy re-check → WAL-aware backup + **verified restore** → install FFmpeg →
**Phase A** (deploy `7bfade9`, auto-migrate v6→v9, auth off) → **Phase B**
(`AUTH_REQUIRED=1`, `AUTH_MULTI_USER=1`, owner bootstrap) → post-deploy
verification, each with a verification gate and a two-axis (code + data) rollback.

**Production remains 3.5.8 / v6** until the runbook is run. The one agreed
production-side item still to confirm is that the v6→v9 migration applies cleanly
to the *live* DB (validated on a fresh DB locally; the runbook backs up + verifies
the live DB first as the safety net).

## Confidence separation

- **Confirmed (reproduced):** all local verification above; GitHub publish.
- **Not yet confirmed:** any production behavior (deploy, live migration, real
  Telegram, real auth against the live account) — pending server access.

## Next action to finish the release

Re-enable GMKtec K12 access, then run `deployment-report.md` top to bottom. Each
gate is explicit; stop and roll back on any failure. Nothing here requires a
force-push, a history rewrite, or touching user data.
