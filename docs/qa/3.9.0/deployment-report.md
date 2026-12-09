# mymp4 3.9.0 — Deployment Report

## Цель

Задать версию **3.9.0** (FR-01…FR-11) на GMKtec K12 (`mysw`, `tg-video.service`),
**сохранив** схему v9 и данные, с подтверждением восстановления. 3.9.0 —
**code-only** (нет миграции БД, нет новой инфраструктуры, `.env` не тронут).

## Базовая версия (pre)

- `b05658a` (docs) — 3.8.0 era; `__version__` 3.8.0. `app/__init__.py`
  `__version__ = "3.9.0"` (3.9.0 bump).
- `tg-video.service` active, `NRestarts=0`, `telegram_connected: true`,
  user_id `9014542875`. Data: 8 источников, ~656 queue, ~2078 events, 81 пост,
  1 аккаунт (id=1, @ad4mp4), 1 allowed_user.

## Два деплоя (по стадиям)

### Деплой #1 — полный 3.9.0 (фичи)
- **Pre-deploy бэкап:** online SQLite backup + integrity check (проверяемо).
- `git fetch` → FF-safety check (`87b62a0` ancestor of `c96d514`) →
  `git pull --ff-only` → **`b05658a` → `dfc734c`** (merge фиче-ветки).
- **Restart** (MCP `service_ctl restart tg-video.service confirm=true`).
- Verify: active, `NRestarts=0`, `healthz` 200, `telegram_connected: true`,
  version `3.9.0`, schema v9.

### Деплой #2 — конкурентный фикс
- **Pre-deploy бэкап:** online backup + integrity (проверяемо).
- FF → **`dfc734c` → `0c0eb44`** (per-thread DB, `0c0eb44`).
- **Restart.** Verify: active, `NRestarts=0`, `telegram_connected: true`,
  version `3.9.0`, schema v9.

## Что НЕ менялось в проде (проверено)

- `schema_version` = **v9** (до и после); `.env` — не читался/не копировался.
- `session.session` — не тронут; `data.db` — не удалён/не пересоздан.
- Worker A/B, Tailscale Funnel, Flowseal, mybot, lnd — **не изменялись**.

## После деплоя (пост, read-only проверка)

| чек | факт |
|---|---|
| HEAD (на момент деплоя) | `0c0eb44` (код в проде); сейчас `origin/main`=`4269fb8` (docs-only) |
| `__version__` | 3.9.0 |
| `tg-video.service` | active (NRestarts=0) |
| `healthz` | 200, `telegram_connected: true`, user_id 9014542875 |
| схема | v9 |
| данные | 31 альбом, 116 постов / 6 источников, 1 аккаунт (is_primary=1), queue ~657 |
| бэкап | timer активен (daily 03:15); новый pre-deploy бэкап восстановим |

## ✅ Публичный Cloudflare Worker B — диагностика (завершена 2026-12-09)

- **Публичный адрес:** `https://tg-video-proxy.andrey05812andrey05812.workers.dev/`
  (Worker B → Tailscale Funnel → `127.0.0.1:8080`).
- **Вывод (итог):** Worker B **развёрнут и функционален**. Таймауты на момент
  деплоя (0 bytes) — это **НЕ сбой Worker**, а **известный транзиент Cloudflare
  Edge** (master-doc §4: часть CF Edge-IP принимает TCP, но зависает на
  TLS-handshake ~15 с).
- **Проверка (от `mysw` — валидная внешняя точка; `curl --resolve` на known-good
  CF edge IP по master-doc §4 — `172.64.80.1`, `162.159.140.98`, `8.6.112.5`):**
  - `/` → **200**, 79375 B, `<title>mymp4</title>`;
  - `/healthz` → **200**; `/static/ui-posts.js` → **200**, 48597 B;
  - `/api/state`, `/api/posts` (без initData) → **401** `{"detail":"missing init data"}`
    (защищённый API достижим и отвечает, НЕ 500/таймаут).
- **Причина таймаутов:** Worker B резолвится на CF Edge IP, на которых
  TLS-handshake зависает (по умолчанию на момент проверки — IPv6 `2a06:98c1:…` /
  `188.114.96.x`). Это **маршрутизация Cloudflare Edge, не mymp4 и не сбой
  Worker**; mymp4 не управляет тем, какой edge получает клиент.
- **Funnel-фолбэк** (`https://mysw.taildbba3c.ts.net/`) работает всегда (200,
  быстрый) — доступен как запасной публичный путь.

## Мониторинг (без вмешательства в чужую инфру)

1. Публичный URL доступен, когда клиент роутится на «хороший» CF edge; при
   попадании на «плохой» edge — транзиентный таймаут (сторона Cloudflare,
   master-doc §4). Стороны mymp4 исправлять нечего.
2. Если пользователь сообщит о полной недоступности публичного URL: повторно
   проверить через known-good edge IP (`curl --resolve`) + check-host.net; Worker
   не трогать, пока не подтверждён сбой самого Worker (а не edge).
3. Параллельно с публичным URL пользователи могут пользоваться **Funnel-адресом**.

## Откат

См. [`rollback.md`](./rollback.md). Роллбек = `git checkout 87b62a0` (3.7.6,
v9-совместим) + restart; данные и `session.session` не тронуты.
