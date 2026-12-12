# Reliability & Backups — 3.10.1

## Backup/restore (верифицировано 2026-12-11)

| Проверка | Результат |
|---|---|
| Pre-deploy backup существует | `tg-video-20261211-211849.sqlite3`, 1,097,728 B |
| `PRAGMA integrity_check` на backup | `ok` |
| Schema backup | 10 (снимок до миграции) |
| **Restore-ability:** все id posts/queue из backup присутствуют в live | **0 missing** (backup ⊆ live — restore вернёт полный pre-deploy-снимок) |
| Daily timer | `tg-video-backup.timer` — last 18h ago, next 03:20 MSK |
| История бэкапов | 5 последних (09.12 → 11.12), размеры растут (живые данные) |

Никакой in-place restore не делался (не требовался); проверка — read-only
сверка двух БД.

## FK violation (найдено → устранено)

- **Было:** `PRAGMA foreign_key_check` → 1 нарушение: `sources` rowid=1
  (`channel_id=1`, `category_id=0`) ссылается на несуществующий `categories.id=0`.
  Scratch-запись, **0 ссылок** (posts/queue/sent — пусто).
- **Сделано:** удаление строки (после проверки нулевых refs, на фоне fresh backup).
- **Результат:** `foreign_key_check` — **пусто**; `integrity_check` — ok.

## Данные (hardening)

- `data/data.db` — permissions **600** (было 644); владелец `adelf`, сервис
  работает от `adelf` — без влияния на работу.

## Monitoring

- `/api/monitoring` (auth) — 200, keys: categories, queue, sources, worker, ts.
- Secret-leak scan на payload — CLEAN.
- Health: active, NRestarts=0, telegram_connected=true (проверки 21:19, 21:25, 22:05 MSK).
- Queue: 0 pending, 793 succeeded / 7 dead_letter (total 800 rows, max id 800); dead_letters — только исторический
  source `-1003991024816` («message not found» — upstream удалил сообщения).

## Производительность (3.10.1, production, loopback, 15 запросов/эндпоинт)

| Эндпоинт | p50 / p95 / max (мс) |
|---|---|
| `/healthz` (без auth) | 0 / 12 / 12 |
| `/api/posts` (auth) | 1 / 1 / 1 |
| `/api/monitoring` (auth) | 4 / 4 / 4 |
| `/api/topics` (auth) | 1 / 1 / 1 |
| `/api/rules/global` (auth) | 1 / 1 / 1 |

Регрессии от 3.10.1 нет (новые пути — только `allow_text`-покрытие и
audit-only запись, оба O(1)). Конкурентная модель (300-запросный тест 3.9.0)
прошла в составе 387. Детали: `docs/qa/3.10.0/performance-and-concurrency.md`.

## Ограничения

- Worker A (Bot API proxy): «CF-1010» снят 2026-12-12 (UA-ban; UA `mysw-telegram-bot/1.0`).
  `getWebAppInfo` всё ещё 404 — whitelist методов воркера (GMKtec DevOps); read-back
  через `getUpdates` работает.
- **DC2-уязвимость общего Flowseal-контура** (внешняя, GMKtec DevOps): при длительном
  окне недоступности DC mymp4 с 2026-12-12 поднимается в degraded mode (API жив,
  доставка паузой в durable queue) — инцидент и фикс: final-report.md §Reliability.
- Real-user открытие Mini App из физического Telegram-клиента — за пользователем
  (все компоненты цепочки верифицированы, см. miniapp-access-diagnostics.md).
