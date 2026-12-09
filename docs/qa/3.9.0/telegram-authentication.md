# mymp4 3.9.0 — Telegram Authentication (FR-10)

Статус: **VERIFIED-LOCAL** (unit `tests/test_password_auth.py`,
`tests/test_miniapp_bot.py`; E2E `e2e_391`). Real-TG §5-поток (launcher в реальном
TG) **не прогонялся** в этой сессии.

## Модель доступа (3 слоя)

1. **initData (HMAC-SHA256)** — `app/core/auth.py` (TelegramAuth). Telegram WebApp
   шлёт подписанный `initData`; бот-токен (`BOT_TOKEN`) используется **только**
   для валидации подписи → подтверждает **кто** (TG user_id).
2. **Парольный гейт** (`Access`, `app/core/password_auth.py`) — **общий пароль**
   для **любого** TG-id, подтверждённого валидным `initData` (open-access,
   FR-10). Grant — **7 дней** (часы сервера, `ACCESS_DAYS=7`).
3. **Owner** (`OWNER_ID`) — всегда разрешён + admin (bootstrap пароля в UI).

> **Отличие от 3.7.5:** раньше non-owner **обязан** был быть в `allowed_users`
> (allow-list). FR-10 убирает это пред требование — доступ даёт **валидный
> initData + общий пароль**. Allow-list остаётся как **опциональное** ограничение
> (если строка `allowed_users` явно задана — она действует; owner всегда).

## Lockout (защита от перебора)

- `ATTEMPTS_PER_LEVEL = 5` — один уровень lockout на 5 неудач подряд.
- `LOCKOUT_SEQUENCE` (10 уровней, секунды):
  `60, 300, 600, 3600, 7200, 18000, 36000, 86400, 172800, 604800`
  (1 мин → 5 мин → 10 мин → 1 ч → 2 ч → 5 ч → 10 ч → 24 ч → 2 дн → 7 дн).
- После последнего уровня — остаётся на 7 дней.
- Смена пароля (оператор) сбрасывает активный lockout.

## Revocation (отзыв доступа)

- **Немедленный:** `is_access_granted()` **сначала** проверяет `is_allowed()`
  (owner/allow-list), затем наличие активного (не отозванного) grant. Отзовали —
  API **сразу** недоступно (401).
- `revoke_user()` / `set_user_status(..., 'revoked')` → `_clear_grant()`:
  `access.revoked=1`, `expires_at` очищается.
- **Тест** (`002e97f`): явно утверждается, что после revocation
  `is_access_granted(...) is False`.

## Приоритет состояния `state_of()`

**owner > revoked > blocked > allowed** (действующая строка `allowed_users`
действует выше brute-force lockout). В 3.9.0 была регрессия, инвертировавшая
приоритет — **восстановлена** (`aa24c33`), закреплено тестом.

## Безопасность передачи пароля

Пароль **никогда** не в: URL, query-параметрах, callback_data, логах, БД,
crash-репортах. Только в **POST body** `POST /api/auth/verify`; в БД — только
argon2/PBKDF2-hash. После успеха — очищается из input.

## §5 — Встроенный Mini App launcher bot (опциональный)

`app/core/miniapp_bot.py`, включается `BOT_RUN=1` + `MINI_APP_URL`
(по умолчанию **`BOT_RUN=0`** — прода не меняется, нет конфликта токенов).

- **Self-contained:** собственный Bot API **long-poller** (сырой `getUpdates` /
  `sendMessage` / `deleteMessage`), **без** второго Telethon user-клиента.
- Реагирует на `/start` (и `/start@Botname`), игнорирует channel-post /
  non-user.
- Шлёт inline **Mini App кнопку** (`web_app.url`). Если у юзера есть активный
  grant — текст «Откройте mymp4.»; если нет — подгонка пароля (гейт Mini App
  всё равно enforce-ит доступ).
- `notify_granted(user_id)` помечает launcher-сообщение к удалению.
- **Это НЕ будущий авто-публикующий бот** — только открывает Mini App;
  жёсткой зависимости от внешнего бота нет.

**Верификация:** `tests/test_miniapp_bot.py` (9/9, offline, fake Bot API recorder).

## Эндпоинты

`GET /api/auth/status`, `POST /api/auth/verify`, `POST /api/auth/set-password`,
`POST /api/auth/revoke`; доступ-менеджмент: `GET/POST /api/access/users`,
`POST /api/access/users/{id}/revoke|allow`.
