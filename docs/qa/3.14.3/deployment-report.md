# 3.14.3 §10 — deployment report

## Pre-deploy gate (выполнено, проверено командами)

| Шаг | Результат |
|---|---|
| Prod SHA до деплоя | `57aa3499b9fca61c76447655b4512ff4bd870d53` (3.14.2), tree clean |
| Бэкап SQLite (WAL-safe `sqlite3.Connection.backup`) | `/home/adelf/backups/tg-video/tg-video-20261216-035347-pre3143.sqlite3` |
| integrity_check бэкапа | `ok` |
| Схема бэкапа | meta schema = `13` (без миграций в 3.14.3; user_version=0 — схема живёт в meta, как и в 3.14.2) |
| Объёмы | queue=989, posts=672 |
| Бэкап кода | `tg-video-code-pre3143-20261216-035347.tar` = `git archive` с `57aa349` (62 740 480 байт; первая версия tar с 312MB мусором удалена и переделана через git archive — только отслеживаемые файлы) |
| План откатa | `git checkout 57aa349 && sudo systemctl restart tg-video.service` (schema v13 совместна в обе стороны; DB-бэкап при необходимости) |
| Секреты в diff | нет (diff 3.14.3: код+тесты+docs; `.env`, `data/` не затрагивались) |

## Деплой

| Шаг | Результат |
|---|---|
| `git fetch` + `git merge --ff-only 16e2579` | OK (`57aa349..16e2579`) |
| `app.__version__` на сервере | `3.14.3` |
| argon2 в прод-venv | `argon2 ok` (25.1.0, без pip-операций — новой зависимости нет) |
| `sudo systemctl restart tg-video.service` | OK; **startup занял ~30s** (lifespan ждёт Telegram-соединение через деградированный Flowseal — ожидаемо в этом окне) |
| `systemctl is-active` | `active (running)`, NRestarts=0 |
| journal после рестарта | единственный Traceback = graceful shutdown СТАРОГО процесса (CancelledError в lifespan) — документированный шум |
| healthz | `{"status":"ok","telegram_connected":true}` |
| index.html | отдаёт `v=3.14.3` |

## Post-deploy приёмка (окно ограничено деградацией сети к серверу)

| Проверка | Статус |
|---|---|
| Workflow E2E prod (post 664) | ИСТОРИЧЕСКИЙ ФАКТ: 22/23 (единственный "провал" — некорректный album-check для не-альбомного поста; исправлен в `37c183f`). Прогон ПОСЛЕ фикса упёрся в таймауты сети (Tailscale-путь деградировал, API не отвечал 30s) — фикс НЕ доказывает 23/23. Статус полного workflow-прогона: **NOT_TESTED (ENVIRONMENT_DEGRADED)** |
| Прод-зонд TTFB (до деплоя, 3.14.2) | ВЫПОЛНЕН: 1MB cold 4.95s < 8s (см. production-ttfb-analysis.md) |
| Прод-зонд на 3.14.3 (новые stage-строки) | **NOT_TESTED (ENVIRONMENT_DEGRADED)** — SSH недоступен в окне (3+ повтора с паузами); новый формат `stages=route_entry/auth_done/.../asgi_send` появится в журнале после первого успешного media-стрима |
| Прод smoke (workflow-минимум) | healthz + telegram_connected + v=3.14.3 — **PASS**; полный workflow-smoke — как выше |

## SHA-роли (closeout-корректировка — не путать)

| Роль | SHA | На проде? |
|---|---|---|
| production (установленный код) | `16e2579` | **да** |
| тестовый фикс workflow E2E | `37c183f` | нет (тесты не деплоятся) |
| docs-only коммиты | `c93b38a` + closeout-коммиты | нет |

Прод работает на `16e2579`; последующие коммиты main — тесты/документация и
меняют production-кода не касаются. Деплой вне этой задачи НЕ выполнялся.

## Честная сводка

- Задеплоенная версия: `16e2579` (main, origin/main подтверждён `git ls-remote`).
- Служба работает на 3.14.3, healthz зелёный, Telegram подключён.
- НО полное post-deploy окно приёмки (workflow E2E до конца, зонд на новых
  stage-строках) прервано недоступностью сервера по SSH/туннелю — статус
  NOT_TESTED (ENVIRONMENT_DEGRADED), не PASS. Повтор по чек-листу:
  свежий initData → workflow E2E (post 664) → зонд → проверка
  `stages=` строк журнала.