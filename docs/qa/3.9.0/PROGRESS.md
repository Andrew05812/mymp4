# mymp4 3.9.0 — Working progress (living summary)

> §19: короткая рабочая сводка. Не для Git-истории в деталях — фиксация прогресса.
> Формальный отчёт — `final-report.md`. Трассируемость — `requirements-traceability.md`.

## Старт (2026-12-09)
- Ветка: `feat/3.9.0-user-requirements` (от `2095d02`, = main).
- Production (GMKtec K12): на момент старта **2095d02 / 3.8.0** — НО **сервер временно
  недостижим** (Tailscale ping + public Funnel timeout; `tailscale status` mysw "active; relay hel").
  → все server-dependent шаги (real-TG, enable backup svc/timer, deploy, post-deploy) **deferred**,
  периодически повторяю ping. Локальная работа (код, тесты, UI, docs) — идёт.
- MCP «GMKtec DevOps» в этой сессии **disabled** → используется прямой SSH
  (`-p 2222 adelf@100.116.158.118`, key `~/.ssh/id_ed25519`, sudo passwordless).
- gmktec-infra synced `51becb7`, master-doc прочитан. Границы: работаю только в зоне
  tg-video; Flowseal 1443 — потребитель (не трогаю); mybot/Worker A/Tailscale — не трогаю.

## Ключевой факт архитектуры (важно для FR-10/11)
- mymp4 = **Telethon USER-клиент** (reading, `session.session`, user_id 9014542875) через
  Flowseal MTProxy `127.0.0.1:1443` + **FastAPI Mini App**. `BOT_TOKEN` используется
  **только для валидации initData** (HMAC-SHA256). mymp4 **НЕ запускает бота** сейчас.
- Auth: initData (initData signature proves TG ID) → password gate (`Access`: 7-day grant,
  lockout 5/10 levels, argon2). Текущая модель 3.7.5: **allow-list обязателен**
  (non-owner должен быть в `allowed_users`) → FR-10 требует убрать это ограничение.
- База v9: posts/post_items (albums), access/access_attempts (grants+lockout),
  accounts (reading accounts), allowed_users, sources(+account_id),
  source_settings/category_settings (content filters), queue (full state machine).

## Текущее состояние по FR (code-level, до runtime-верификации)
| FR | Backend/API | UI | Статус (code) |
|----|-------------|----|----|
| 01 nav/hyperlinks | — | 8 tabs + cards | PARTIAL — нужен аудит мёртвых ссылок |
| 02 queue delete/retry | delete/delete_many/retry/cancel/verify-retry/unknown | tab Очередь | PARTIAL→verify E2E + 3-way distinction |
| 03 albums | capture_album, post_items, /media, forward-post | — | likely VERIFIED (3.8.0: 107/18) — re-verify |
| 04 frame regen | regenerate_frame + /regenerate-frame | button? | PARTIAL — verify UI + "different frame" |
| 05 captions/preview | post_render (single), /caption, /rules/preview | — | likely VERIFIED — verify real-post preview |
| 06 post preview | /posts/{id} + /media | modal? | PARTIAL — verify full-preview modal |
| 07 per-post actions | caption/delete/regen/forward | — | PARTIAL — verify 4 actions per post |
| 08 topics/types | source/category settings (filters) | Правила | PARTIAL — verify topic-type + compatibility |
| 09 Previous Posts | /posts (list), forward-post | tab История | PARTIAL — verify GLOBAL section + multi-select |
| 10 auth | password/7day/lockout DONE; allow-list gate | password screen | PARTIAL — drop allow-list prereq + §5 bot flow |
| 11 multi-account | accounts CRUD+QR+connect+reassign | tab Аккаунты | PARTIAL — verify dedup import + real-TG |

## Deferred (server down)
- real-TG multi-account (FR-11), real-TG album delivery re-check (FR-03),
  FR-10 §5 bot flow real-TG verification, enable backup svc/timer, deploy + post-deploy.

## Порядок работы
1. [x] investigate + this summary + requirements-traceability.md
2. [ ] FR-10 core: any-TG-ID + role separation (local, unit-tested) — HIGH
3. [ ] FR-09 Previous Posts global section + multi-select forward (verify/complete)
4. [ ] FR-01 navigation audit + fix dead links
5. [ ] FR-05/06/07 preview parity + per-post actions (verify/complete)
6. [ ] FR-02 end-to-end verify (3-way distinction, idempotency)
7. [ ] FR-08 topic types + compatibility
8. [ ] Flow F: /api/posts count (q) fix + N-parallel concurrency test
9. [ ] FR-10 §5 bot component (env-gated) + FR-11 dedup import (mock-tested)
10. [ ] UX/UI audit + 9-width visual QA
11. [ ] full regression (2 OS) + security
12. [x] server back → real-TG + enable backup + deploy + post-deploy + 22 docs

## Завершение (2026-12-09)

- Все пункты «Порядок работы» выполнены (code + тесты + UI + docs). Сервер вернулся;
  деплой 3.9.0 в прод выполнен (`0c0eb44`), git/`origin/main` = `4269fb8` (docs-only).
- **Публичный Worker B развёрнут и функционален** (диагностика 2026-12-09: транзиент
  Cloudflare Edge, не сбой Worker) — см. `deployment-report.md`.
- **Честный итог + статусы FR** (FR-01/FR-11 → `VERIFIED-LOCAL`, is_primary →
  `VERIFIED-PROD-DATA`) — `FINAL-CLOSEOUT.md` (новый), `final-report.md`,
  `requirements-traceability.md`.
