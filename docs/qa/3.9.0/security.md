# mymp4 3.9.0 — Security

## Цепочка аутентификации (3 слоя)

1. **initData** (HMAC-SHA256 против `BOT_TOKEN`) — доказывает TG user_id
   (ни один чужой user_id не пройдётся без валидной подписи Telegram WebApp).
2. **Парольный гейт** — общий пароль (argon2/PBKDF2-hash в `settings`),
   grant 7 дней, lockout 5×10 уровней.
3. **Owner** (`OWNER_ID`) — всегда, admin.

Защищённые эндпоинты за `auth_dep` → **401** без валидного initData + grant.
(Проверено в проде: `GET /api/monitoring` без initData → 401.)

## Фраза «open-access» — угрозная модель (FR-10)

- **Уязвимость:** кто угодно с валидным initData Telegram (т.е. любой
  пользователь, открывший Mini App) может **попробовать** общий пароль.
- **Митигация:** общий пароль + **lockout** (5 неудач → 60 с, до 7 дн) +
  **revocation** (оператор закрывает). Перебор **заблокирован** lockout-лестницей.
- **Не ослаблено:** owner-всегда, argon2-hash, отзыв, 7-day grant.
- Пароль **не** в URL/query/callback/logs/DB/crash — только POST body.

## Категории проверок

| вектор | что проверено |
|---|---|
| **SQLi** | только parameterized queries (`?`) во всех store; raw-SQL только с константами |
| **XSS** | frontend экранирует title/category (regression test из 3.8.0 сохранён); `node --test` 19/19 |
| **path traversal / symlink escape** | storage/frames — orphan-only, restore-safety keep=5; файлы читаются из контролируемых каталогов |
| **session protection** | `session.session` — только Telethon user-session (reading); не выгружалась/не копировалась |
| **секреты в ответах** | MCP/логика скрывают секреты; `.env` не читался ради любопытства |
| **initData tampering** | HMAC-SHA256 + age-limits (initData не старше порога) |
| **lockout bypass** | логика `is_allowed()` → lockout → grant; revocation поверх lockout |

## Что в 3.9.0 связано с безопасностью

- **Open-access** (FR-10): расширен набор «кто может попытаться» — закрыто
  lockout + revocation (не ослабление).
- **`state_of()`** приоритет (owner > revoked > blocked > allowed) восстановлен
  (`aa24c33`) — операторский revocation показывается выше brute-force.
- **Per-thread DB** (§8, `0c0eb44`): исключает порчу данных/курсоров под
  конкурентностью (надёжность, не новая уязвимость).
- **`is_primary`** (FR-11, `0890813`): UI корректно скрывает «Удалить» на
  основном аккаунте (меньше surface для ошибочного действия).

## Логи без секретов

Логирование — без паролей, токенов, API_HASH, MTProxy secret, персональных
данных. В проде после деплоя: **0** новых ошибок/исключений (кроме ожидаемого
`CancelledError` при graceful shutdown **старого** процесса).

## Ограничение (честно)

Полный security-аудит с реальным перебором/атаками **не проводился** (нет
песочницы для атак на живом проде). Закрыто: статический аудит кода (SQLi/XSS/
path/session), unit/E2E на auth, отсутствие секретов в логах/ответах, lockout/
revocation.
