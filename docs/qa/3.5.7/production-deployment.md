# 3.5.7 — Production deployment (P1)

## Механизм
Штатный `docs/DEPLOYMENT.md` → раздел "Updating" (`tg-video.service` запускает
`python app.py` напрямую из git-checkout, не Docker):
```
git pull
.venv/bin/python -m compileall -q app.py app/ config.py
.venv/bin/python -m pytest tests/ -q
sudo systemctl restart tg-video.service
sudo systemctl status tg-video.service
curl -fsS http://127.0.0.1:8080/healthz
```
(ruff в venv не установлен — корректность покрыта compileall + pytest.)

## До deployment
- production commit: **`219c1ac`** (3.5.4)
- PID: `611697`
- Backup: создан и проверен (см. `backup-and-rollback.md`)
- Проверка diff: только `processor.py` runtime; **нет миграции схемы**

## Deployment (выполнено)
- `git pull` → fast-forward **`219c1ac → e5a8e30`**
- `compileall` → OK
- production `processor.py` после pull: `VIDEO_DELIVERY_FAILED/VIDEO_RETRY` = **0**
  (избыточные эмиты удалены — фикс на месте)
- `.venv/bin/python -m pytest tests/` → **133 passed** (в production venv)
- `systemctl restart tg-video.service` → **active**

## После deployment (проверено)
| Проверка | Результат |
|---|---|
| production commit | **`e5a8e30`** |
| `systemctl is-active` | **active** |
| PID (был 611697) | `800620` (новый) |
| NRestarts | **0** (нет restart loop) |
| `/healthz` | `{"status":"ok","telegram_connected":true}` |
| Telegram | user session authorized (user_id=9014542875) |
| Worker | "Queue worker started (parallel=2)" |
| Очередь (сохранность) | **514** задач (510 succeeded, 4 dead_letter) — как в backup; 0 stuck `sending` |
| История | events 1621 → 1623 (live, продолжается запись) |
| Журнал (err) | **нет** новых ошибок/traceback |

## Вывод
Исправление истории из 3.5.6 **выпущено в production** штатным механизмом,
данные и существующие задачи сохранены, сервис healthy, фикс подтверждён в
запущенном коде. Rollback не потребовался.
