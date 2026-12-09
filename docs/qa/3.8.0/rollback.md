# mymp4 3.8.0 — Откат (rollback plan)

План безопасного отката к последней рабочей версии (`3.7.6` / commit `87b62a0`)
в случае, если после деплоя 3.8.0 служба не работает или ведёт себя неверно.
Служба **никогда** не остаётся в неисправном состоянии без объяснения.

## Принципы

- **Данные (SQLite + session.session) НЕ трогаем** при откате кода — откатывает
  только код/конфиг. Схема БД 3.8.0 **additive + идемпотентная** (v9, та же, что в
  3.7.6), поэтому откат кода к 3.7.6 **совместим** с БД (миграции не «откатываются»,
  но 3.7.6 читает ту же схему v9 без потерь).
- **`.env`, `session.session`, `data/data.db`** — не пересоздаём, не удаляем.
- Откат — **быстрая** операция (git checkout + restart), не переустановка.

## Артефакты, создаваемые ПЕРЕД деплоем 3.8.0 (на сервере)

Создаются в начале деплоя (см. deployment-report):
- **`/home/adelf/backups/tg-video-<TS>/`** — WAL-aware бэкап `data.db` (через
  `VACUUM INTO` / `conn.backup`, проверено восстанавливаемым) + `session.session`
  + snapshot кода (HEAD) + `.env` snapshot (без вывода секретов).
- **`/home/adelf/projects/tg-video/.env.pre-3.8.0`** — snapshot конфига (Phase B
  config-only rollback).

## Процедура отката кода (основная)

```bash
ssh -i 'C:\Users\Andre\.ssh\id_ed25519' -p 2222 adelf@100.116.158.118
cd /home/adelf/projects/tg-video
# 1) текущее состояние (до)
systemctl status tg-video.service
git -C . log --oneline -1        # покажет 3.8.0 commit
# 2) откат кода к последней рабочей (3.7.6)
git -C . fetch origin
git -C . checkout 87b62a0        # 3.7.6 (последняя рабочая в проде)
#    (схема БД v9 совместима; код 3.7.6 её читает)
# 3) вернуть конфиг если 3.8.0 его менял (Phase B)
#    (в 3.8.0 .env НЕ меняется: AUTH_* уже были в 3.7.6)
# 4) рестарт
systemctl restart tg-video.service
# 5) проверка
sleep 5
systemctl status tg-video.service          # active, NRestarts не растёт
journalctl -u tg-video.service -n 30 --no-pager   # no TypeError/traceback
curl -fsS http://127.0.0.1:8080/healthz     # telegram_connected: true
```

## Откат конфигурации (если 3.8.0 менял `.env`)

В 3.8.0 `.env` **не меняется** (auth уже был в 3.7.6). Если бы менялся — вернуть из
`/home/adelf/projects/tg-video/.env.pre-3.8.0` + `systemctl restart`.

## Откат данных (крайний случай — только если БД повреждена)

**Никогда** при простом откате кода. Только если обнаружено повреждение схемы/данных
(не ожидается: 3.8.0 не меняет схему — v9 в 3.7.6 и в 3.8.0):
```bash
# восстановить data.db из последнего проверенного бэкапа
cp /home/adelf/backups/tg-video-<TS>/data.db /home/adelf/projects/tg-video/data/data.db
systemctl restart tg-video.service
```

## Критерии «нужен откат»

- Служба не стартует / падает в цикле (NRestarts растёт).
- Traceback/TypeError в логах после старта.
- `telegram_connected` не `true` в течение разумного времени.
- Mini App не открывается / ключевые эндпоинты 500.
- **Если NONE из этого** — откат не требуется.

## После отката

1. Зафиксировать причину (в GitHub issue / отчёт).
2. Не «чинить по беглому» — диагностировать (systematic debugging).
3. Изменения 3.8.0 **сохранены в Git** (ветка `feat/3.8.0-comprehensive-upgrade`
   и commit'ы) — откат кода на сервере НЕ удаляет их; можно вернуться после фикса.
