# mymp4 3.7.0 — Data Model

Расширение существующей схемы (CURRENT_VERSION 6 → 7). Идемпотентные миграции,
обратная совместимость с v1–v6, без потери данных.

## Новые таблицы

### posts — единый объект поста (отделён от queue и sources)
```sql
CREATE TABLE IF NOT EXISTS posts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     INTEGER NOT NULL,          -- sources.channel_id
    account_id    INTEGER,                   -- accounts.id (NULL = основной)
    origin_chat   INTEGER NOT NULL,          -- chat_id исходного сообщения
    origin_msg_id INTEGER NOT NULL,          -- message id исходного сообщения
    grouped_id    INTEGER,                   -- media group id (альбом), NULL = одиночный
    kind          TEXT NOT NULL,             -- photo|video|album|document|link|text
    media_type    TEXT NOT NULL,             -- первичный тип (video/photo/doc/...)
    caption       TEXT,                      -- исходная/редактируемая подпись
    caption_mode  TEXT DEFAULT 'keep',       -- keep|template|custom
    caption_template TEXT,
    frame_path    TEXT,                      -- сгенерированный кадр (одиночное видео)
    frame_source  TEXT,                      -- auto|manual|none
    ts            REAL NOT NULL,             -- время обнаружения
    deleted_at    REAL,                      -- мягкое удаление из mymp4
    UNIQUE(source_id, origin_msg_id)
);
CREATE INDEX IF NOT EXISTS idx_posts_source ON posts(source_id);
CREATE INDEX IF NOT EXISTS idx_posts_grouped ON posts(grouped_id);
CREATE INDEX IF NOT EXISTS idx_posts_ts ON posts(ts DESC);
CREATE INDEX IF NOT EXISTS idx_posts_account ON posts(account_id);
```
- **Альбом**: все элементы = один пост (`kind='album'`, `grouped_id` задан,
  `caption` — подпись; порядок элементов хранится в `post_items`).
- **Удаление поста** = `deleted_at` (мягкое); original Telegram-сообщение
  **не** трогается; история событий/очереди сохраняется.

### post_items — элементы альбома (порядок)
```sql
CREATE TABLE IF NOT EXISTS post_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,                    -- 1..N порядок в альбоме
    origin_msg_id INTEGER NOT NULL,
    media_type TEXT NOT NULL,                -- photo|video|...
    file_ref TEXT,                            -- file reference / локальный путь
    UNIQUE(post_id, origin_msg_id)
);
CREATE INDEX IF NOT EXISTS idx_post_items_post ON post_items(post_id, pos);
```

### access — авторизация по паролю (отдельно от user-данных)
```sql
CREATE TABLE IF NOT EXISTS access (
    user_id       INTEGER PRIMARY KEY,       -- Telegram user id
    granted_at    REAL,                       -- когда выдан доступ
    expires_at    REAL,                       -- granted_at + 7 дней
    revoked       INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS access_attempts (
    user_id       INTEGER PRIMARY KEY,
    fails         INTEGER NOT NULL DEFAULT 0,
    locked_until  REAL,                       -- серверное время окончания блокировки
    last_fail_at  REAL
);
```
- Пароль **не хранится здесь**. Отдельно: `settings` ключ `auth.password_hash`
  (argon2id), либо env `AUTH_PASSWORD_HASH`. Пароль **никогда** не логируется.
- Блокировки: 1/5/10/60 мин/2/5/10/24 ч/2/7 дней (последовательность в
  `app/core/auth.py`); `fails` и `locked_until` в БД → переживают перезапуск.

### accounts — Telegram-аккаунты (мультиаккаунт)
```sql
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT,                            -- @username (если есть)
    user_id INTEGER UNIQUE,                   -- Telegram user id
    session_path TEXT,                        -- путь session-файла
    status TEXT NOT NULL DEFAULT 'active',    -- active|disabled|error
    created_at REAL NOT NULL,
    last_seen REAL
);
CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts(status);
```
- Основной аккаунт `@ad4mp4` — обычная запись (не спец-кейс); `account_id=1`.
- `sources.account_id` (см. ниже) связывает источник с аккаунтом.

## Изменённые таблицы

### queue (+3 колонки, v7)
```sql
ALTER TABLE queue ADD COLUMN account_id INTEGER;   -- через какой аккаунт
ALTER TABLE queue ADD COLUMN post_id INTEGER;      -- ссылка на posts.id
ALTER TABLE queue ADD COLUMN deleted_at REAL;      -- мягкое удаление задания
```
- **Удаление задания** = `deleted_at` (мягкое) для активных/ошибочных;
  `processing/sending/delivery_unknown` — только с подтверждением и синхронизацией
  с worker (не удаляем во время необратимой отправки).
- История (`events`) при удалении задания **сохраняется** — `events` отдельна.

### sources (+1 колонка, v7)
```sql
ALTER TABLE sources ADD COLUMN account_id INTEGER REFERENCES accounts(id);
```
- `NULL`/`1` = основной аккаунт (обратная совместимость).

### settings (ключи)
- `auth.password_hash` — argon2id хеш (только хеш).
- `auth.access_days` = 7.
- `auth.owner_id` (дублирует OWNER_ID для backend-проверки).

## Границы модулей (для будущего бота автопубликации)
- Парсинг (sources/processor) **не** зависит от доставки (queue/forward).
- `posts` — чистый контент-объект; `queue` — доставка; `accounts` — сессии.
- Внутренний API (`app/api/ops.py`) использует эти сущности; будущий модуль
  автопубликации сможет читать `posts`/`accounts` без переписывания бота.

## Миграция
- `CURRENT_VERSION` 6 → 7 в `app/core/db.py`. Идемпотентно
  (`CREATE TABLE IF NOT EXISTS`, `ADD COLUMN` только если колонки нет).
- Обратная совместимость: старые БД v6 открываются, `account_id`/`post_id`/
  `deleted_at` заполняются дефолтами; `sources.account_id=NULL` = основной.
