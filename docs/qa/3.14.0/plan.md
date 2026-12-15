# 3.14.0 — план работ и исходный аудит

Дата: 15.12.2026. Проверяющий/исполнитель: tg-video DevOps.

## 0. Исходное состояние (перепроверено 15.12 перед стартом)

| Факт | Значение |
|---|---|
| local `main` = `origin/main` | `b325ffb` (docs-only поверх prod-рантайма) |
| Production HEAD (mysw) | `dd50813` = runtime 3.13.1 |
| `tg-video.service` | active, NRestarts=0, healthz ok, telegram_connected=true |
| Схема SQLite | v13 |
| Рабочее дерево | clean |

## 1. Performance baseline (prod, 127.0.0.1:8080, initData владельца)

| Endpoint | p50 | max |
|---|---|---|
| /api/posts?limit=100 | 7 мс | 18 мс |
| /api/posts?limit=100&q=8837 | 1 мс | 2 мс |
| /api/posts?limit=500 | 23 мс | 24 мс |
| /api/events?limit=50 | 2 мс | 2 мс |
| /api/queue?limit=100 | 6 мс | 6 мс |
| /healthz | 0 мс | 1 мс |

**Вывод:** backend API не является источником зависаний Mini App (все p50 ≤ 23 мс).
Причины «зависаний» лежат в: (а) media/Telegram-слое (стримы, обрывы), (б)
frontend-состояниях плеера/панелей, (в) поведении WebView.

## 2. Аудит архитектуры (текущее состояние)

- **Auth (FR-10):** ядро сильное — `password_auth.py` (Argon2id/PBKDF2,
  lockout-лестница 60с→7дн, allowlist, grants 7 дней, audit). API: status/verify/
  set-password/revoke + access/users CRUD. **Дыры против ТЗ 3.1:** нет
  включения/отключения парольной защиты (сейчас «наличие пароля» = гейт), нет
  смены пароля с подтверждением старого + запретом повтора, нет массового отзыва
  «все, кроме владельца», нет owner-UI-раздела «Безопасность».
- **Streaming (3.12.0):** `media_stream.py` — range-aware стрим через
  `iter_download` (offset/limit, msg_data refresh), 206/416/HEAD, ticket-auth,
  account-aware резолв. **Дефекты:** (1) обрыв Telegram-стрима посередине →
  тихий обрыв тела при полном Content-Length (логи `sent=0/…`, `sent=1M/13M`)
  — плеер может зависнуть в «Загрузка видео…» без ошибки; (2) нет ограничения
  параллельных Telegram-стримов; (3) на фронте нет авто-повтора при
  network-обрыве (только при истечении тикета).
- **Frontend:** api() с AbortController+20с таймаутом, debounce поиска 350 мс,
  bounded thumb/media кэши (300/…), seq-номер запросов каталога — база есть.
  Слабые места: нет единого catch-up при возврате сети, состояние
  «Загрузка видео…» без таймаута, диагностика API-латентности отсутствует.
- **Редактор (3.13.0):** режимы keep/replace/tpl, live-preview серверного
  рендера, «По правилам», 4096-лимит. Форматирование (entities) оригинала при
  ручном редактировании не сохраняется — задокументированное ограничение,
  полный entities-pipeline = отдельная большая задача (риск регрессий send).

## 3. План работ (волны)

1. **FR-10 управление паролем** (бэкенд + API + owner-UI «Доступ»→парольный
   блок): gate enable/disable с подтверждением, смена пароля (old+confirm,
   запрет повтора, опциональный массовый отзыв), revoke-others.
2. **Streaming hardening:** параллельный семафор, явный abort соединения при
   неполной передаче, фронтенд: авто-повтор network-ошибок (1 раз, backoff),
   таймаут «Загрузка видео…», proof-тесты постепенности (fake slow client:
   first-byte << total, точные байты, 206, resume).
3. **Mini App reliability:** онлайн/офлайн индикатор + авто-повтор активный
   вкладок при возврате сети; диагностика (кольцевой буфер API-латентностей и
   ошибок, без секретов) — вкладка Мониторинг.
4. **Регрессия:** pytest (Windows + Linux Docker), frontend node-тесты,
   прогон prod workflow E2E после деплоя.
5. **Релиз:** bump 3.14.0, миграция (settings-ключи, аддитивно), backup,
   deploy, smoke, final-report.md.

Вне объёма (честно зафиксировано в отчёте): entities-сохранение в ручном
редактировании; реальная 2-account/Android приёмка (BLOCKED_OWNER); Worker B
(внешний инцидент).

## 4. Критерии готовности (связаны с ТЗ §24)

- Все старые тесты зелёные + новые (auth-management, streaming proof,
  reliability).
- Prod: активен, 0 traceback, /api/* 200, workflow E2E зелёный.
- Откат: git revert + restore-backup (schema-миграции аддитивные).
