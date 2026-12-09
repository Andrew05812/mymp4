# mymp4 3.9.0 — Rollback

## Триггеры отката (production не работает после обновления)

- `tg-video.service` не active после restart / цикл restart (NRestarts растёт).
- `healthz` не 200 / `telegram_connected: false` (не из-за MTProxy-инфраструктуры).
- Критические 500 на ключевых эндпоинтах (не изолированные).
- `schema_version` изменился (в 3.9.0 этого **нет** — v9 до/после).
- Потеря данных / несогласованность БД.

## План отката (безопасный, данные сохраняются)

3.9.0 — **code-only** (нет миграции, schema v9). Откат = откат **кода** +
**restart**; **данные и `session.session` не тронуты**.

```bash
# (на mysw) — откат к последней известной рабочей версии 3.7.6 (v9-совместим)
cd /home/adelf/projects/tg-video
# 1) pre-rollback бэкап (на всякий случай; restore-safety-механизм тоже есть)
cp -a data/data.db /home/adelf/backups/pre-rollback-$(date +%Y%m%d-%H%M%S).db
# 2) откат кода (FF-совместимый parent; НЕ force, НЕ переписывание истории)
git checkout 87b62a0        # 3.7.6 (v9-совместим)
# 3) restart
systemctl restart tg-video.service   # в MCP: service_ctl restart tg-video.service confirm=true
# 4) verify
systemctl status tg-video.service
curl -fsS http://127.0.0.1:8080/healthz
```

- **Целевая точка:** `87b62a0` (3.7.6, v9-совместим) — пред-3.9.0 рабочая версия.
- **Rollback-бэкап 3.7.6** уже на сервере:
  `/home/adelf/backups/tg-video-3.7.6-20261207-170208` (data.db integrity ok).
- После отката: `schema_version` должен остаться **v9**; `telegram_connected:
  true`; публичный адрес / Funnel — без изменений.

## Если нужно вернуться **на** 3.9.0 (после отката)

```bash
cd /home/adelf/projects/tg-video
git checkout 0c0eb44   # вершина 3.9.0 (per-thread DB fix)
systemctl restart tg-video.service
curl -fsS http://127.0.0.1:8080/healthz
```

## Правила

- **Не force-push**, **не переписывание истории**, **не удаление чужих
  изменений**.
- **Не выгружать** `.env`, `session.session`, `data.db` (WAL) наружу.
- **Не трогать** другие сервисы (mybot, RailwayWizzard, Samba, Uptime Kuma,
  Tailscale, cloudflared, Flowseal, lnd).
- Если откат тоже не спасает — восстановить `data.db` из **pre-rollback бэкапа**
  (верифицированный) и разбирать причину.
- **Перед откатом** — сохранить текущие изменения в Git (если есть) и объяснить
  причину.

## Прогнозируемость

3.9.0 — additive по коду (новые тесты, опциональный launcher, per-thread DB),
**без миграции** → откат к 3.7.6/3.8.0 **низкорискованный** и сохраняет данные
(v9-совместимость).
