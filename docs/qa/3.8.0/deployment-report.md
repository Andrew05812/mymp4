# mymp4 3.8.0 — Deployment report (GMKtec K12)

Деплой 3.8.0 на GMKtec K12 (`mysw`). Дата: 2026-12-09 (UTC). Исполнитель:
tg-video DevOps.

## 1. Границы и предполётная проверка

- **`gmktec-infra` синхронизирован** (`git pull --ff-only`), HEAD `51becb7ae`,
  master-документ `GMKTEC_TELEGRAM_INFRASTRUCTURE.md` **перечитан целиком** (по
  обязательной CROSS-REFERENCE 08.12.2026).
- **Граница соблюдена** (разделы 6, 8, 12 master-doc): деплой 3.8.0 затрагивает
  **только зону tg-video** (код сервиса, `/home/adelf/projects/tg-video`).
  **НЕ трогали**: Flowseal `127.0.0.1:1443`, Worker A, Worker B, Tailscale,
  cloudflared, mybot, `.env`, `session.session`, данные.
- **Деплой = чистый код**: без изменения схемы (v9), без `.env`, без инферензии.

## 2. Read-only сверка состояния до деплоя

| параметр | значение |
|---|---|
| git HEAD (сервер) | `87b62a0` (3.7.6) |
| service | active, running, NRestarts 0 |
| healthz | `telegram_connected: true` |
| schema_version | 9 |
| данные | sources 8, queue 656, events 2075, posts 81, post_items 154, accounts 1, allowed_users 1 |
| auth | AUTH_REQUIRED + AUTH_MULTI_USER (значения не выводились) |
| working tree | clean |

## 3. Публикация в GitHub

- Ветка `feat/3.8.0-comprehensive-upgrade` (8 коммитов поверх `a99c5cc`) → push.
- **PR #1** (base `main`) → https://github.com/Andrew05812/mymp4/pull/1.
- Merge state `CLEAN`/`MERGEABLE` → **merge commit** (без squash/rewrite/force).
- `origin/main`: `a99c5cc` → **`c96d514`** (merge commit).

## 4. Pre-deploy backup (WAL-safe, verified restorable)

Каталог: **`/home/adelf/backups/tg-video-3.8.0-pre-20261209-004942`**
- `data.db` — WAL-aware backup через sqlite3 backup API (приложение продолжает
  работать), `PRAGMA integrity_check = ok`; сверка строк: queue 656, events 2075,
  posts 81, sources 8.
- `session.session` — копия (не перемещалась).
- `HEAD` — текущий коммит, который заменяется (`87b62a0...`).
- `env.snapshot` — копия конфига (для config-only rollback; не выводилась).

Плюс уже существующая rollback-точка 3.7.6:
`/home/adelf/backups/tg-video-3.7.6-20261207-170208`.

## 5. Развёртывание (code)

1. `git fetch origin`.
2. **Проверка fast-forward**: `git merge-base --is-ancestor 87b62a0 origin/main` →
   **FF-SAFE** (production `87b62a0` — предок `c96d514`; дивергенции нет, force не
   нужен).
3. `git pull --ff-only origin main` (через безопасный инструмент):
   `Updating 87b62a0..c96d514 Fast-forward` (30 файлов, +1511/−42).
4. Рестарт службы штатным механизмом `tg-video.service` (через MCP `service_ctl`;
   обычный `systemctl` от adelf не имеет прав, sudo в MCP заблокирован — policy).

## 6. Проверки после деплоя (все пройдены)

| проверка | результат |
|---|---|
| service | active/running, **новый PID 2684517** (старый 1906340), started 00:55:21 |
| **NRestarts** | **0** (чистый рестарт, без crash-цикла) |
| git HEAD | `c96d514` (merge PR #1) |
| `app.__version__` | **3.8.0** |
| healthz | `telegram_connected: true` |
| Telegram | `user session authorized (user_id=9014542875)` (реальный id владельца) |
| startup | Queue worker started (parallel=2), Uvicorn running on 127.0.0.1:8080 |
| schema_version | **9** (без миграции — 3.8.0 не меняет схему) |
| данные | queue 656, posts 81, sources 8 (без потерь), events 2075→2078 (live-активность) |
| integrity_check | **ok** |
| ошибки в логах | только **documented-benign CancelledError** от shutdown СТАРОГО процесса (1906340) — уже задокументирован как benign в 3.7.6 (commit a99c5cc); новый процесс 2684517 — 0 ошибок |
| публичный Mini App | `https://tg-video-proxy.andrey05812andrey05812.workers.dev/` → **HTTP 200**, 79010 bytes, `<title>mymp4</title>`; статики 200 + `Cache-Control: no-cache` |
| soak | через ~5 мин: PID стабильный, NRestarts 0, CPU-активность нормальная |

## 7. 3.8.0-артефакты на сервере

- `deploy/backup_tg_video_db.py` (WAL-бэкап-скрипт в репо).
- `deploy/tg-video-backup.service` + `deploy/tg-video-backup.timer` (daily backup).
- **Примечание**: backup service/timer развёрнуты на диск (в составе кода), но
  **не активируются** автоматически этим деплоем — их включение (enable) — отдельное
  согласованное действие (systemd unit), чтобы не менять поведение без задачи.
  Текущий daily backup (существующий, 3.7.6) остаётся рабочим.

## 8. Rollback (если понадобится)

См. [`rollback.md`](./rollback.md). Кратко: `git -C /home/adelf/projects/tg-video
checkout 87b62a0` (3.7.6, схема v9 совместима) + рестарт; данные не трогаются;
конфиг (если бы менялся) — из `env.snapshot`. Rollback-точка:
`/home/adelf/backups/tg-video-3.8.0-pre-20261209-004942`.

## 9. Итог

**3.8.0 развёрнут и работает** на GMKtec K12: код `c96d514`, версия 3.8.0,
Telegram подключён (реальный user_id), данные нетронуты, схема v9, публичный Mini
App открывается, ошибок нет, soak стабилен. Деплой прошёл по безопасной процедуре
(backup → FF-проверка → ff-only → штатный рестарт → верификация).
