# mymp4 3.9.0 — Architecture Review

Обзор архитектурных изменений релиза и обоснование. Все изменения — над
существующей базой (SQLite, Telethon user-client, FastAPI Mini App); движок БД
не менялся, схема v9 не менялась.

## Ключевой факт (сохранено)

mymp4 = **Telethon USER-клиент** (reading, `session.session`, user_id 9014542875)
через Flowseal MTProxy `127.0.0.1:1443` (общая инфраструктура, **не менялась**) +
**FastAPI Mini App**. `BOT_TOKEN` используется **только для валидации initData**
(HMAC-SHA256). В 3.9.0 добавлен **опциональный** встроженный launcher (FR-10 §5),
по умолчанию **выключен** (`BOT_RUN=0`).

## Изменения по блокам

### 1. Open-access auth (FR-10) — `app/core/password_auth.py`
- 3.7.5: доступ требовал allow-list (`allowed_users`). 3.9.0 (FR-10): **любой**
  Telegram-идентификатор, подтверждённый валидным `initData`, может пройти через
  общий пароль. Grant — **7 дней** (часы сервера).
- **Lockout:** `ATTEMPTS_PER_LEVEL=5`, `LOCKOUT_SEQUENCE = [60, 300, 600, 3600,
  7200, 18000, 36000, 86400, 172800, 604800]` (10 уровней, 60 с → 7 дн).
- **Owner** (`OWNER_ID`) — всегда разрешён + admin. **Revocation** блокирует
  немедленно: `is_access_granted()` сначала проверяет `is_allowed()`, затем
  сбрасывает grant.
- `state_of()` — приоритет **owner > revoked > blocked > allowed** (дефект
  инверсии восстановлен, `aa24c33`).
- Пароль: **никогда** в URL/query/callback/logs/DB/crash — только в POST body,
  в БД — только argon2-hash.

### 2. Global «Previous Posts» (FR-09) — `app/core/posts.py`, `app/api/ops.py`
- `GET /api/posts` теперь принимает **опциональный** `source_id` (нет = глобальный
  каталог). Общий конструктор WHERE `_where_posts()` гарантирует, что список и
  `count` **не могут разойтись**; `count` учитывает `q`/kind/source (был дефект:
  count не учитывал текстовый `q`).
- UI переиспользует карточку поста / превью / действия / forward.

### 3. Встроенный Mini App launcher (FR-10 §5) — `app/core/miniapp_bot.py`
- **Self-contained**: собственный Bot API long-poller (сырой `getUpdates`), без
  второго Telethon user-клиента. **Опциональный**: `BOT_RUN=0` по умолчанию
  (поведение прода не меняется), требует `MINI_APP_URL`.
- **Не является** будущим авто-публикующим ботом: только открывает Mini App.
  Жёсткой зависимости от внешнего бота нет. `set_bot()`/`get_bot()`/
  `stop_bot()`/`reset_for_tests()`.

### 4. Per-thread DB connections (defect §8) — `app/core/db.py`
- Было: **одна** sqlite3-соединение (`check_same_thread=False`) общая для
  event-loop, worker и API threadpool **без сериализации** → под нагрузкой
  порча курсоров + утечка implicit-транзакции одного треда в commit другого →
  **500** (`TypeError: NoneType ... subscriptable` на COUNT;
  `InterfaceError: bad parameter`).
- Стало: **`ThreadLocalConnection`** — каждое соединение привязано к вызывающему
  треду (однаconn на тред к одному WAL-файлу). Конкурентность между conn-ами
  остаётся на SQLite file locking (`busy_timeout`). `check_same_thread=False`
  внутри per-conn. Проведено в `app.py:84` (`db_conn = ThreadLocalConnection(...)`).

## Наработка без регрессий

- SQLite — тот же движок, `ThreadLocalConnection` — обёртка, не смена движка.
- Storage (orphan-only, restore-safety keep=5) — без изменений.
- Delivery/processing pipeline — без изменений (усилена только надёжность DB).
- Аутентификация расширена (open-access), не ослаблена: lockout + revocation +
  owner-всегда сохранились.

## Архитектурные решения / обоснование

- **Open-access по умолчанию** (`AUTH_OPEN_ACCESS=1`): требование FR-10 — общий
  пароль для любой подтверждённой TG-личности. Уязвимость (перебор) закрыта
  lockout 5×10 + revocation. Owner (admin) не затрагивается.
- **Per-thread conn**, а не глобальный lock: глобальный lock не исключает
  «общую» implicit-транзакцию; per-thread conn — корректный паттерн для
  multi-thread sqlite и не деградирует (WAL + busy_timeout).
- **Launcher opt-in**: не ломает текущий прода и не создаёт конфликта токенов
  (Telegram отвечает 409 Conflict при двух поллерах одного токена).
