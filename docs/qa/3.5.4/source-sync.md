# 3.5.4 · P3 согласованность источников (B-8): бот ↔ Mini App

## Архитектура (почему согласованность гарантирована)

Бот **не хранит своё** состояние источников — он читает/пишет **ту же** SQLite, что и
Mini App: `/home/adelf/projects/tg-video/data/data.db`. Бот (из Docker) выполняет
операции через `host_run_json("python3 -c <скрипт>")` на хосте — один read-only
запрос или одна транзакция (upsert `source_pause` + запись `admin_audit`), затем
**readback-верификация**. Единый источник истины = согласованность по построению.

## Таблица соответствия (объект → бот → Mini App → результат)

| Объект / действие | Бот (bot.py) | Mini App | Общий state | Результат |
|---|---|---|---|---|
| Список источников | `tgv_sources_data()`: `sources`+`events` (top-8 за 7д) | `GET /api/state` (полный список) | таблица `sources` | ✅ consistent (комплементарные виды) |
| Пауза (запись) | `tgv_source_set_paused`: upsert `source_pause` (resume_at=None, reason='mysw_bot') + `admin_audit`, **readback** | `PauseStore.pause(cid, until)` (reason=None) — ta же SQL | `source_pause(source_id,paused_at,resume_at,reason)` | ✅ consistent (одна SQL) |
| Возобновление (запись) | `DELETE FROM source_pause WHERE source_id=?` | `PauseStore.unpause` — тот же DELETE | `source_pause` | ✅ consistent, **idempotent** |
| Чтение статуса паузы | `paused_at IS NOT NULL AND (resume_at IS NULL OR resume_at>now)` | `PauseStore.is_paused` — та же формула | `source_pause` | ✅ **одна семантика истечения** |
| Истечение паузы | `resume_at<=now` → снята | `_expire_due` удаляет `resume_at<=now` (лениво) | `source_pause` | ✅ одинаково |
| Отладка/аудит | пишет `admin_audit` (action, target, detail) | пишет `admin_audit` | `admin_audit` | ✅ оба пишут |
| Разбиение по категориям | чтение `assignments`/`categories` (через events) | `GET /api/categories` | `categories`, `assignments` | ✅ consistent |
| Мониторинг/активность | top-8 по `events` (7 дней) | 24-ч per-source через `monitoring` | `events` | ✅ комплементарно (одни данные) |

## Cross-interface проверка (сделано на тестовой БД, не production)

Сценарий: применить **оба write-пути** к одной БД и прочитать **оба read-пути**:

- Mini App: `PauseStore.pause(1001, until=+24h)` (reason=None) — путь `/api/sources/pause`.
- Бот: точная SQL `tgv_source_set_paused` для 1002 (resume_at=None, reason='mysw_bot') + `admin_audit`.
- Чтение: `PauseStore.is_paused` (Mini App) **и** SQL `tgv_sources_data` (бот).

Результат: **10/10** (артефакт `curated/source-sync.json`):

| # | Проверка | Результат |
|---|---|---|
| 1 | Mini App пауза 1001 (24h) сохранена (resume_at=+24h, reason=None) | ✓ |
| 2 | Бот пауза 1002 (∞) сохранена (resume_at=None, reason='mysw_bot') | ✓ |
| 3 | Mini App видит 1001 paused (timed) | ✓ |
| 4 | Mini App видит 1002 paused (∞) | ✓ |
| 5 | Бот-read видит 1001 paused (timed) | ✓ |
| 6 | Бот-read видит 1002 paused (∞) | ✓ |
| 7 | **СООТВЕТСТВИЕ**: оба интерфейса видят 1001 paused | ✓ |
| 8 | **СООТВЕТСТВИЕ**: оба интерфейса видят 1002 paused | ✓ |
| 9 | **СООТВЕТСТВИЕ**: resume_at 1001 идентичны у обоих | ✓ |
| 10 | Idempotent: двойное resume 1002 → не paused, без противоречия | ✓ |

**Вывод**: пауза/возобновление/истечение источника работают идентично из обоих
интерфейсов; повторные действия идемпотентны (upsert / no-op DELETE); состояния
не противоречат.

## Осознанные отличия (не дефекты)

1. **Пауза бота всегда ∞** (`resume_at=None`), Mini App умеет timed (1h/6h/12h/24h).
   Это по дизайну: в клавиатуре бота нет выбора длительности; UI бота прямо говорит
   «сроки и полное управление — в Mini App». Полнота — в Mini App, бот даёт быстрое
   ∞-действие. `reason`-колонка отличает источник (`'mysw_bot'` vs `None`).
2. **Активность**: бот показывает top-8 за 7 дней (сводка), Mini App — полный список с
   24-ч метриками. Комплементарные представления одних и тех же `events`.

## Конкурентность (заметка, без изменения модели доступа)

Бот пишет через **отдельное** SQLite-соединение (подпроцесс на хосте, `timeout=15`),
Mini App держит персистентное соединение с process-внутренней `db_lock`. Кросс-процессную
конкурентность обеспечивает **WAL** + 15-с таймаут + retry: писатель сериализуется,
краткие блокировки улаживаются таймаутом. Для низкочастотных ручных пауз это безопасно.
Модель доступа (общая SQLite, без HTTP API для бота) **не менялась** — по P0/задаче.

## Дефекты

**Функциональных дефектов согласованности не обнаружено.** Единственная находка —
см. `defects.md` (фикстура `explore_qa.py`: пустой initData экранировал подписанный
→ false failure; исправлено отдельным `shot.py`/`interactive_354.py`).
