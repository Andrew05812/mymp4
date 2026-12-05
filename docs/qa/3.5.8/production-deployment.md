# 3.5.8 — Production deployment (D-357-1)

## WAL-aware backup (до deploy)
- Метод: **SQLite online backup API** (`src.backup(dst)`) — согласованное копирование
  при активном WAL (не `cp`).
- Файл: `/home/adelf/backups/tg-video/backup-3.5.8-pre-d3571-20261205-083244.db`
- Проверка: **size 524288**, `integrity_check` **ok**, `schema_version` **6**,
  таблицы: 13 (sources, queue, events, sent, admin_audit, source_pause, ...),
  queue **516** (512 succeeded, 4 dead_letter), events **1629**, копию можно читать.
- Не опубликована в GitHub (приватный каталог).

## Rollback (подготовлен, не потребовался)
- Пред. production commit: **`e5a8e30`**; пред. PID `800620`.
- Без restore БД (схема не менялась): `git checkout e5a8e30 -- app/core/queue.py app.py`
  + `systemctl restart tg-video.service`.
- Post-rollback healthcheck: `systemctl is-active` + `/healthz` + `telegram_connected`.

## Deployment (штатный, docs/DEPLOYMENT.md)
1. `git pull origin main` → `e5a8e30 → a0dd060` (fast-forward)
2. `compileall` → OK
3. `pytest` → **136 passed**
4. `systemctl restart tg-video.service`

## Post-deploy
- `tg-video.service`: **active**; PID **`811318`**; **NRestarts 0** (нет restart loop)
- `/healthz`: `{"status":"ok","telegram_connected":true}`
- Production commit: **`a0dd060`**
- D-357-1 подтверждён как **работающий** код (queue.py single-emit, app.py handler без дубля)
- Worker: "Queue worker started (parallel=2)"
- Очередь **сохранена**: 516 (512 succeeded, 4 dead_letter) — данные не потеряны
- Журнал: **без ошибок**

## Вывод
D-357-1 выпущен штатным механизмом, без повреждения данных, без restart loop.
History теперь показывает ровно одно `video.enqueued` на реальный переход.
