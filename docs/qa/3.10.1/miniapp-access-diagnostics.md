# P0 Mini App Access — Diagnostics & Fix

## Симптом

Mini App не открывался у пользователя из Telegram (кнопка меню бота → пустая
загрузка / таймаут).

## Диагностика (цепочка Telegram client → bot → URL → proxy → FastAPI)

| Шаг | Проверка | Результат |
|---|---|---|
| 1. Бот | `getMe` через Worker A | `@mimp4bot`, id 9071380477 — ок |
| 2. Menu button | `getChatMenuButton` | URL указывал на **Worker B** (`tg-video-proxy…workers.dev`) |
| 3. Worker B (CF) | 5 HTTP-запросов healthz | **2/5 ок, 3/5 таймаут TLS handshake (12s)** — CF-edge-специфичный сбой (известный, см. 3.10.0) |
| 4. Funnel (Tailscale) | 3 запроса | **3/3 ок, ~15ms** — стабилен |
| 5. FastAPI | `http://127.0.0.1:8080/healthz` на mysw | `{"status":"ok","telegram_connected":true}` |
| 6. initData auth | HMAC-проверка owner-запроса | 200 на `/api/monitoring` — auth-цепочка цела |

**Root cause:** кнопка меню бота указывала на **нестабильный Worker B**
(Cloudflare Edge intermittently hanging on TLS handshake). Сервер (FastAPI),
auth и Funnel были здоровы всю время — пользователю просто не доставалась
страница, когда CF edge падал.

## Фикс (выполнен)

1. `setChatMenuButton` → **`https://mysw.taildbba3c.ts.net/`** (Tailscale
   Funnel — прямой, стабильный путь, ~15ms).
2. Подтверждено `getChatMenuButton` — URL обновлён.
3. Worker B оставлен как вторичный/fallback, но НЕ является точкой входа.

## Что НЕ можно верифицировать автоматом

Финальное «пользователь открыл приложение из своего Telegram» — физическое
действие клиента; все технические компоненты (URL, DNS/edge, FastAPI, initData,
API) проверены по цепочке. Если симптом повторится после фикса — смотреть
`getChatMenuButton` (URL мог быть перезаписан) и Funnel-статус в Tailscale.

## Известный лимит (не mymp4)

- Worker B: CF edge TLS-hang (2/5 timeouts на момент диагностики). В зоне
  ответственности GMKtec DevOps (инфраструктура), не развёртывался/не
  перестраивался — Funnel является primary.
- 2026-12-11 дополнительно: Worker A отдавал CF **1010** на обa egress
  (Windows, mysw) — read-back Bot API отложен (см. real-telegram-acceptance.md).
