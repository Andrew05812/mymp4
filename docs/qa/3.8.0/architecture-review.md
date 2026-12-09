# mymp4 3.8.0 — Архитектурный обзор

Консервативный обзор архитектуры: компоненты, ключевые решения и **почему они
правильны для этого масштаба** (не «повторить микросервисы»).

## 1. Компоненты

```
Telegram (MTProxy 127.0.0.1:1443)
        │  polling (user session)
        ▼
FastAPI (127.0.0.1:8080)  ── tg-video.service (systemd)
  ├─ API layer (app/api): /api/state, /api/posts, /api/queue, /api/monitoring, ...
  ├─ core (app/core):
  │    db.py        — SQLite (1 conn + RLock + WAL, timeout=30), migrations v2→v9
  │    posts.py     — посты/альбомы (классификация, capture, list_for_source)
  │    queue.py     — очередь задач (claim/lease, recover, stale_inflight, prune)
  │    processor.py — воркер (обработка: загрузка, FFmpeg frame, доставка)
  │    account_manager.py — многоаккаунт (client per account, failover)
  │    auth.py      — Telegram WebApp initData (HMAC-SHA256)
  │    password_auth.py   — пароль-гейт + allow-list + owner + lockout
  │    storage.py   — orphan-only cleanup + restore-safety (self-prune 5)
  │    backup.py    — WAL backup + restore_plan (только-план)
  │    events.py    — EventLog (аудио-лог, source_id, correlation)
  └─ static/ + index.html — Mini App (vanilla JS, mobile-first)
        ▲
        │  Cloudflare Worker (tg-video-proxy) → Tailscale Funnel
   Browser / Telegram Mini App
```

## 2. Ключевые решения и их обоснование

### 2.1 SQLite (НЕ PostgreSQL) — осознанный выбор

- **Масштаб**: 1..N пользователей, low-traffic. Пиковая нагрузка — единицы
  RPS. SQLite покрывает это с огромным запасом (замеры: p99 < 30 ms, см.
  [`performance.md`](./performance.md)).
- **Одно соединение + `RLock` + WAL** — детерминированная корректность:
  конкурентный доступ сериализуется, WAL позволяет writer + reader, `timeout=30`
  защищает от «database is locked».
- **Без отдельного СУБД-процесса** — меньше компонентов, проще бэкап
  (копия файла + `VACUUM INTO`), проще восстановление.
- **Когда это сломалось бы**: если бы потребовалось (a) горизонтальное
  масштабирование на несколько нод, (b) десятки параллельных писателей, (c)
  аналитические запросы по гигабайтам. **Ничего из этого в roadmap нет.**
  Смена СУБД — только при реальной технической необходимости (п. 5 задания).

### 2.2 Один воркер + очередь с lease

- Очередь `queue` + воркер `processor` (single-flight per task, `claim` с lease).
- **`recover()` на старте**: PROCESSING→PENDING, SENDING→delivery_unknown
  (идемпотентность по `idempotency`). **`stale_inflight()`** (3.8.0) — сигнал
  зависшего воркера (не авто-возврат, а явный индикатор для мониторинга/алерта).
- **Почему single-worker**: детерминизм доставки (нет гонок на один пост),
  простая семантика idempotency. Для low-traffic это избыточно надёжно.

### 2.3 Аутентификация в 3 слоя (см. `auth-security.md`)

`initData` HMAC (кто из Telegram) → allow-list (кем разрешён доступ) →
пароль (owner + non-owner). **Owner всегда разрешён** (id == OWNER_ID).
Username НЕ идентификатор (надёжен только Telegram id).

### 2.4 Одиночный caption-renderer

`post_render.render_post_caption` — **единая** точка рендера: preview == applied.
`replace` = заданный текст финален; `append`/`prepend` = комбинация с ORIGINAL;
`remove` = пусто. Убирает класс бага «превью ≠ то, что ушло».

### 2.5 Orphan-only storage (без агрессивного TTL)

`storage.py`: **никогда** не удаляет медиа пользователя по TTL. Удаляет только
orphan-файлы (не привязаны к живой строке `post_items` / post id). `restore-safety`
само-прунится до 5. См. [`storage.md`](./storage.md).

### 2.6 Асинхронность — только где нужно

- Асинхронно: Telegram polling, загрузка медиа, FFmpeg (subprocess await),
  delivery (сетевые вызовы).
- Синхронно (в RLock): SQLite (быстрые операции, синхронный доступ проще +
  надёжнее для single-conn).
- **Не асинхронизируем SQLite** (asyncio-обёртки над SQLite дают сложность без
  выгоды на этом масштабе).

## 3. Что проверено в 3.8.0 как архитектурно-здоровое

- **Индексы** покрывают все горячие запросы (EXPLAIN QUERY PLAN: использование
  индексов, нет SCAN) — `performance.md`.
- **Пагинация** везде (LIMIT/OFFSET) — нет «вернуть весь поток».
- **N+1 устранён** (posts) — `performance.md`.
- **Graceful shutdown** (SIGTERM) — регрессионный тест POSIX; проверено в проде
  (3.7.6): «received 15, stopping cleanly», 0 TypeError.
- **Crash recovery** (`recover()`) — процессинг→pending, sending→delivery_unknown.
- **Миграции** additive + идемпотентные, version в `meta.schema_version`.

## 4. Замечания / риски (не блокирующие)

- **Один процесс = единая точка отказа.** Митигация: systemd `Restart=on-failure`
  + WAL + `recover()` + бэкапы. Для low-traffic приемлемо (RTO минимален:
  перезапуск + recover).
- **RLock сериализует запись** — при росте числа писателей станет узким.
  Митигация: текущая нагрузка мала; при росте — вынос горячих путей.
- **FFmpeg как внешний процесс** — `asyncio` await, таймаут; без FFmpeg кадры
  недоступны (остальное работает; `ffmpeg_available` в /api/state).

## 5. Вывод

Архитектура **адекватна масштабу** (low-traffic Telegram-инструмент): простая,
детерминированная, надёжная (WAL+recover+backup), без избыточной сложности
(микро-сервисы, отдельная СУБД, message-брокер). 3.8.0 не ломает архитектуру —
точечные улучшения (worker-stall signal, N+1 fix, backup versioning, overflow
menu) + QA-покрытие. **Рефакторинг/смена СУБД не требуется** (и не делается).
