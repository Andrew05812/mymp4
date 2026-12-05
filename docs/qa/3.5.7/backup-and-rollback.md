# 3.5.7 — Backup и rollback

## Backup (создан ДО deployment)

- **Способ**: SQLite **online backup API** (`src.backup(dst)`) — WAL-aware,
  консистентная снапшот-копия даже при активном WAL (не `cp` основного файла).
- **Путь**: `/home/adelf/backups/tg-video/backup-3.5.7-pre-deploy-20261205-070728.db`
  (приватная директория, не в git).
- **Проверка копии**:
  - размер 524288 байт (совпадает с живым `data.db`);
  - `PRAGMA integrity_check` → **ok**;
  - `schema_version` = 6 (текущая);
  - строки: sources=7, queue=514, events=1621, admin_audit=37, source_pause=0, sent=470;
  - выборка реальных source_id и последнего события → данные на месте.
- Production **продолжал работать** во время создания (read-only snapshot).

## Rollback (подготовлен, НЕ использовался)

Поскольку **схема БД не менялась**, откат — **только код**, без восстановления БД.

| Параметр | Значение |
|---|---|
| Предыдущий production commit | `219c1ac` |
| Запущенный PID до деплоя | `611697` |
| Резервная копия БД | `backup-3.5.7-pre-deploy-20261205-070728.db` |

### Команды отката (если потребуется)
```bash
cd /home/adelf/projects/tg-video
git checkout 219c1ac -- app/core/processor.py   # вернуть старый файл
# (или: git reset --keep 219c1ac && git pull --ff-only)
sudo systemctl restart tg-video.service
sudo systemctl status tg-video.service
curl -fsS http://127.0.0.1:8080/healthz
```
### Проверка после отката
- `systemctl is-active tg-video.service` → active;
- `grep -c "VIDEO_DELIVERY_FAILED\|VIDEO_RETRY" app/core/processor.py` → 3 (старая версия);
- `/healthz` → ok; очередь сохранена (514 задач).

## Статус
- Backup: **создан и проверен**.
- Rollback: **подготовлен**; после успешного деплоя **не потребовался**.
