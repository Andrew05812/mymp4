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
| HEAD | `0c0eb44` (`main`; фиче-ветка head `a85d53f`, merge `dfc734c`) |
| `__version__` | 3.9.0 |
| `tg-video.service` | active (NRestarts=0) |
| `healthz` | 200, `telegram_connected: true`, user_id 9014542875 |
| схема | v9 |
| данные | 31 альбом, 116 постов / 6 источников, 1 аккаунт (is_primary=1), queue ~657 |
| бэкап | timer активен (daily 03:15); новый pre-deploy бэкап восстановим |

## ⚠️ Отдельно: публичный Cloudflare Worker (открытый пункт)

- **Публичный адрес:** `https://tg-video-proxy.andrey05812andrey05812.workers.dev/`
  (Worker B → Tailscale Funnel → `127.0.0.1:8080`).
- **Наблюдение (на момент деплоя):** Worker **таймаутит (0 bytes)** при повторных
  запросах. Диагностика:
  - `http://127.0.0.1:8080/` (локальный app) → **200** + `<title>mymp4</title>`;
  - `https://mysw.taildbba3c.ts.net/` (Tailscale Funnel) → **200, быстрый
    (0.25–0.65 s)**;
  - падает **только** hop **Worker** → вероятно **транзиент Cloudflare-стороны**
    (адрес работал раньше в сессии).
- **Причина недоступна в сессии:** Worker развёрнут **напрямую в Cloudflare**
  (не в deployable-репо); повторный деплой требует **Cloudflare API**
  (в сессии недоступен).
- **Вывод (честно):** app + Tailscale Funnel **VERIFIED**; публичный Worker hop
  **BLOCKED/monitoring**. **Прямой Funnel-фолбэк**
  (`https://mysw.taildbba3c.ts.net/`) **работает**.

## План мониторинга / действия (без вмешательства в чужую инфру)

1. Повторно проверить публичный Worker B (и Funnel) через несколько минут/часов.
2. Если Worker по-прежнему 0 bytes — **редеплоить Worker B** (через Cloudflare
   dashboard/API; Worker B — компонент tg-video, входит в зону ответственности),
   **не** трогая Worker A/Flowseal/Tailscale.
3. До восстановления — пользователи пользуются **Funnel-адресом** (работает).

## Откат

См. [`rollback.md`](./rollback.md). Роллбек = `git checkout 87b62a0` (3.7.6,
v9-совместим) + restart; данные и `session.session` не тронуты.
