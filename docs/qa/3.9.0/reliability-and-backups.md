# mymp4 3.9.0 — Reliability & Backups

## Ежедневный бэкап (подтверждён восстановимым)

- **Механизм:** `tg-video-backup.{service,timer}` — daily в **03:15**
  (service — oneshot, timer активен). Скрипт `deploy/backup_tg_video_db.py`.
- **Метод:** **online SQLite backup API** (`src.backup(dst)`) — консистентен
  даже при записи app; → временный файл → `PRAGMA integrity_check` → **атомарный
  rename** в место. 30-дневный retention.
- **Подтверждено в сессии:** timer активен (last run 03:15, NRestarts=0),
  свежие бэкапы 12/07, 12/08, 12/09; **новый** pre-deploy бэкап:
  `Integrity: ok`, `schema: 9`, все таблицы на месте (sources, queue, posts,
  post_items, accounts, allowed_users, access). **Восстановим.**

## Worker-stall detection (не «ложно-здоров»)

- `Queue.stale_inflight()` (`app/core/queue.py`) — в-полёте задачи
  (processing/sending), чей **lease истёк** (`lease_until < now`). Живой процесс
  всё ещё может иметь **зависший** воркер — этот сигнал не даёт пайплайну
  выдавать себя за «всё ок».
- `GET /api/monitoring` несёт блок `worker` (в т.ч. stale-счёт) + UI-баннер.
- **Тесты (§8):** `tests/test_queue.py` — в-полёте задача с истёкшим lease
  видна `stale_inflight` (и processing, и sending); завершение задачи снимает
  сигнал.

## Per-thread DB connections (defect §8) — `app/core/db.py`

- **Проблема:** одна общая sqlite3-соединение без сериализации → порча курсоров
  + утечка транзакции под нагрузкой → **500** (`NoneType` на COUNT,
  `InterfaceError`).
- **Решение:** `ThreadLocalConnection` — per-thread conn к одному WAL-файлу.
  Каждый тред пользуется **своей** conn/курсором/транзакцией; между conn —
  SQLite file locking (`busy_timeout=30`). Проверено: 300 конкурентных
  `GET /api/accounts` → **0** ошибок (было много 500). Визуальная QA: 0
  исключений в логе (было 2).
- **Регрессионный тест:** `tests/test_concurrency_db.py`.

## Graceful shutdown

- `loop.add_signal_handler(sig, _on_signal, sig)` — `SIGTERM` → flush + стоп
  клиентов + SVC_STOP. Подтверждено в `linux_compat.sh` (12/12:
  «SIGTERM -> graceful shutdown»). В проде после restart: единственный
  `CancelledError` — от **старого** процесса при его shutdown (документирован,
  benign), **не** ошибка.

## Что НЕ менялось

- Движок SQLite (WAL), orphan-only storage (restore-safety keep=5), delivery
  pipeline — без изменений; только **усилены** надёжность DB (per-thread) и
  сигнал мониторинга.
