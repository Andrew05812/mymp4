# Final Report — mymp4 3.10.0 (FR-08 Topics)

## What shipped

A real, production-safe **Topics routing system** (FR-08):

- **Entity + storage:** `topics` table (schema v10), `Topic` model, additive +
  idempotent v9→v10 migration.
- **Policies:** per-Topic content types, numeric filters, keyword filters,
  source/category scope, caption handling — all backed by the **same
  `RuleConfig`/`evaluate()`/`apply_caption()`** the legacy rules use.
- **Routing:** a post may hit several Topics; a concrete destination at most
  once (dedup); albums sent intact per destination; `filtered` (with a reason)
  when nothing matches.
- **Preview == send:** the UI preview and the send path call the same engine
  (asserted by tests).
- **API:** `/api/topics` CRUD + `routing-mode` + `/{id}/preview` +
  `route-preview`, all auth-protected.
- **UI:** a «Топики» tab (list/create/edit/enable/disable/delete/preview +
  routing-mode switch), responsive + light/dark.
- **Back-compat:** `routing_mode` defaults to `legacy` → **3.9.0 behaviour
  unchanged** until the operator opts into `topics`.
- **Safety:** deleting a Topic never touches `posts`/`sent`/history; per-
  destination `delivered_dests` log prevents duplicate delivery on retry.
- **Version:** `3.10.0`, schema `10`.

## Verification (honest statuses)

| Area | Result |
|---|---|
| pytest Windows | **371 passed, 1 skipped** |
| pytest Linux Docker (prod OS) | **372 passed, 0 skipped, exit 0** (full re-run 2026-12-10; [`linux-regression.log`](linux-regression.log)) |
| ruff `app/` | **clean** |
| Frontend | **19/19** + `node --check` OK |
| Topics E2E (`e2e_393`) | **21/21** |
| Existing E2E (390/391/392) | **ALL PASS** (no regression) |
| Visual QA | **387 / 0 failed / 167 shots / 0 console** |
| Migration v9→v10 | idempotent, data-safe (tests) |
| Real-TG Topics forum delivery | **BLOCKED** (no safe test channel) |

## FR-08 status

- **VERIFIED-LOCAL** — entity, CRUD, policies, scope, routing decision, dedup,
  preview==send, UI, migration, back-compat, no-regression.
- **BLOCKED** — real-TG forum delivery (needs a safe test channel / second
  account; never faked).

## Non-negotiables honored

- No fake PASS / screenshots / metrics.
- No secrets in diffs/commits/screenshots.
- No destructive git (feature branch → clean merge; no force/reset).
- No shared-infra change (Flowseal / Worker A / Tailscale / mybot untouched).
- No second auto-publishing bot.
- Albums kept whole; user data (posts/sent/queue) never touched by Topic CRUD.
- Production default stays `legacy` → deployment does **not** change live
  delivery until Topics is explicitly enabled.

## Remaining (real) items

1. **Real-TG Topics acceptance** — BLOCKED on a safe test channel/account
   (documented in `real-telegram-acceptance.md` + `known-limitations.md`).
2. **Production deploy** — gates are green; deploy when scheduled (procedure +
   rollback in `deployment-report.md` / `rollback.md`). Post-deploy, the operator
   opts into `topics` mode separately after a supervised first real-TG delivery.

## Documents

22 files in `docs/qa/3.10.0/` (see `README.md` index) + Topics-tab screenshots
in `docs/qa/3.10.0/screenshots/`.
