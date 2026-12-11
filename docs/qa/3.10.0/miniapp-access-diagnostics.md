# P0 Mini App Access — Diagnostics (3.10.0 goal, fixed 2026-12-11)

> Полный документ: [`../3.10.1/miniapp-access-diagnostics.md`](../3.10.1/miniapp-access-diagnostics.md)

**Симптом:** Mini App не открывался из Telegram (кнопка меню → таймаут).

**Root cause:** `getChatMenuButton` указывал на **Worker B**
(`tg-video-proxy…workers.dev`) — Cloudflare Edge intermittently hang на TLS
handshake (3/5 запросов таймаут 12s; 2/5 ок). FastAPI, initData-auth и Funnel
были здоровы всю цепочку (`healthz` ok, telegram_connected=true).

**Фикс:** menu button → **Tailscale Funnel** `https://mysw.taildbba3c.ts.net/`
(3/3 ок, ~15ms); подтверждено `getChatMenuButton`. Worker B — fallback, не
точка входа.

**Верификация цепочки:** bot (getMe) → URL (getChatMenuButton) → Funnel (HTTP)
→ FastAPI (healthz) → initData HMAC (200 /api/monitoring). Физическое открытие
клиентом — за пользователем; все технические компоненты проверены.
