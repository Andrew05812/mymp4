# 3.5.9 — Production deployment (D-357-2)

## WAL-aware backup (до deploy)
- Метод: **SQLite online backup API** (`src.backup(dst)`) — согласованное
  копирование при активном WAL (журнал в `wal` mode). Не `cp`.
- Файл: `/home/adelf/backups/tg-video/backup-3.5.9-pre-deploy-20261205-114434.db`
- Проверка: **size 532480** (nonzero), `integrity_check` **ok**, `schema_version`
  **6**, **13** таблиц, queue **519** (515 succeeded, 4 dead_letter) — совпадает с
  живой БД, events **1640**. Копию можно читать.
- Не опубликована в GitHub (приватный каталог).

## Rollback (подготовлен)
- Исходный commit: **`a0dd060`**; исходный PID `811318`.
- **Без миграции схемы** → откат кода, **без restore БД**:
  ```
  git checkout a0dd060 -- app/core/processor.py static/ui-ops.js
  sudo systemctl restart tg-video.service
  ```
- Post-rollback: `systemctl is-active` + `/healthz` + `telegram_connected`.
- Если после backup были законные production-записи — БД **не** восстанавливают
  поверх (не теряем новые данные). В данном релизе миграции нет, поэтому откат
  кода достаточен.

## Deployment (штатный, docs/DEPLOYMENT.md «Updating»)
1. `git pull origin main` → `a0dd060 → 6a3ffb4` (fast-forward)
2. `.venv/bin/python -m compileall -q app.py app/ config.py` → OK
3. `.venv/bin/python -m pytest tests/ -q` → **143 passed**
4. `.venv/bin/python -m ruff check app/ app.py` → 2 **предсуществующих**
   предупреждения в `app.py` (I001 import sort, F401 unused `time`) — не из
   D-357-2, не блокирующие (pytest/compileall OK); в этом релизе не исправлены.
5. `sudo systemctl restart tg-video.service`

## Post-deploy
- `tg-video.service`: **active**; PID **`835855`**; **NRestarts 0** (нет restart loop)
- `/healthz`: `{"status":"ok","telegram_connected":true}`
- Production commit: **`6a3ffb4`**
- D-357-2 подтверждён как **работающий** код: `mark_unknown` в `_send_album`
  присутствует, старый слепой fallback **удалён**
- Worker: "Queue worker started (parallel=2)"
- Очередь **сохранена**: 519 (515 succeeded, 4 dead_letter) — данные не потеряны
- Журнал: **без ошибок/traceback** (только предсуществующее benign-предупреждение
  `python-socks not installed`)

## Вывод
D-357-2 выпущен штатным механизмом, без повреждения данных, без restart loop.
Неопределённый результат отправки альбома теперь не вызывает повторную отправку.
