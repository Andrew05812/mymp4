# MYMP4 3.14.3 — финальный отчёт

Ветка: `fix/3.14.3-security-stream-acceptance` → `main`.
Релиз-коммит: `16e2579` (код+версия+docs), последующий фикс теста: `37c183f`.
Прод: развёрнут `16e2579`, служба active, healthz ok, telegram_connected=true.
Статус релиза: **DEPLOYED — POST-DEPLOY ACCEPTANCE PARTIAL** (полное окно
приёмки прервано деградацией сети к серверу; см. deployment-report.md).

## 1. По задачам (дефект → изменение → тест → статус)

| Задача | Дефект/основание | Изменение | Тест | Статус |
|---|---|---|---|---|
| §2 Argon2id | Тихий PBKDF2-downgrade при сбое импорта argon2 | `PasswordHashingUnavailable`, hash refused-before-SQL, API 503, legacy verify сохранён (`a370e8f`) | 9 новых + 57 существующих | **DONE** |
| §3 Stage-семантика | `iter_created`≠начало GetFile; `first_http`≠первый HTTP-байт | 9 точек route_entry→asgi_send; `TimedStreamingResponse` (ASGI send subclass); Telethon 1.45 facts по исходному коду (`eab08d4`) | 7 новых + 3 обновлённых + 66 стриминговых | **DONE** |
| §4 E2E | Формулировка фазы D не соответствовала assertions; mid-stream NOT_TESTED в 3.14.2 | docstring честный; E3 добавлена и исполнена → **NOT_TESTED с доказательствами** (Chromium прозрачно резюмирует обрезанное тело); E1/E2 разделены (`b9c5fc7`) | 2 полных прогона 41/41 ×2 | **DONE** |
| §5 Аудит стриминга | — | без изменений кода (дефектов не найдено) | 76 тестов + чек-лист в streaming-acceptance.md | **DONE** |
| §6 Прод TTFB | Flowseal churn + недоступность сервера | зонд до деплоя выполнен | 1MB 4.95s<8s PASS; stage-строки 3.14.3 NOT_TESTED | **ЧАСТИЧНО** |
| §7 Парольная поверхность | — | — | 66 тестов зелёные | **DONE** |
| §8 Полный регресс | — | — | 644/2skip Win, Docker EXIT=0, node 48/48 | **DONE** |
| §10 Деплой | — | 16e2579 на прод | healthz/v=3.14.3/NRestarts=0 | **DONE** (acceptance partial) |

## 2. Argon2id (итог §2)

Новые пароли — ТОЛЬКО `$argon2id$` (t=3, m=64MiB, p=2). Без библиотеки:
отказ с HTTP 503, БД не пишется, ни один ответ не сообщает об успехе.
Legacy `pbkdf2$` проверяется stdlib-путём всегда. Argon2id-хеш без
библиотеки — отдельное состояние «алгоритм недоступен», не «неверный
пароль». Доказано 9 изолированными тестами (включая реальный ImportError и
4-фазный API-тест с subprocess) + 57 регрессионными.

## 3. Стриминг/TTFB (итог §3, прод-замеры)

| Интервал | Прод-замер (post 664, 7.08MB) |
|---|---|
| route→auth→resolve→sem | ≈0–1ms (стабильно все замеры) |
| Telegram GetFile round-trip | 1.0s (near-end) … 5.0s (mid 1MB cold) |
| backend после чанка → ASGI send | ≈0–1ms |
| **TTFB почти целиком** | **Telegram-side** (подтверждение ENVIRONMENT_DEGRADED) |

Новая схема имён (route_entry/auth_done/resolve_done/sem_acquired/
iter_created/first_await_start/first_telegram_chunk/first_yield/asgi_send)
задокументирована в ttfb-stage-semantics.md; на проде появится после
первого успешного стрима на 3.14.3.

## 4. E2E по сценариям (2 полных прогона A–J + E3)

| Сценарий | Прогон 1 | Прогон 2 |
|---|---|---|
| A–C, E1 (401 auto-recovery), E2 (manual retry), F (ticket expiry+position), G1 (natural watchdog), G2 (synthetic), H, I, J | PASS (41/41) | PASS (41/41) |
| E3 mid-stream cut | **NOT_TESTED** (cut consumed=true, errEvents=0 — Chromium resume) | **NOT_TESTED** (то же) |

## 5. Наборы тестов

| Набор | Результат | Код возврата |
|---|---|---|
| pytest Windows (полный) | 644 passed, 2 skipped | 0 |
| pytest Linux Docker (полный) | все зелёные | 0 |
| node frontend | 48/48 | 0 |
| password security | 66 | 0 |
| streaming | 76 | 0 |
| browser E2E ×2 | 41/41 ×2 | 0 |

## 6. Прод

| Факт | Значение |
|---|---|
| production_commit | `16e2579dd072c8c9315591b8e4217f432ac34bd1` |
| main_head_commit | `37c183f` (тестовый фикс поверх релиза; origin/main подтверждён) |
| release_code_commit | `16e2579` |
| Бэкапы | `tg-video-20261216-035347-pre3143.sqlite3` (integrity ok, schema 13) + `tg-video-code-pre3143-20261216-035347.tar` (git archive 57aa349) |
| Служба | active, NRestarts=0, healthz ok, telegram_connected=true, v=3.14.3 |
| Workflow E2E prod | функциональные проверки зелёные до сетевой деградации; полный прогон NOT_TESTED (ENVIRONMENT_DEGRADED) |
| TTFB-зонд | PASS по порогу (1MB 4.95s<8s); stage-строки 3.14.3 NOT_TESTED |

## 7. Остаточные проблемы (классификация)

| Проблема | Класс |
|---|---|
| Полный post-deploy workflow-прогон и stage-строки 3.14.3 на проде не выполнены: SSH/туннель к серверу нестабильны (4+ окна деградации по 10–20 мин; API 30s timeout в одном окне) | ENVIRONMENT_DEGRADED |
| Flowseal churn 18–59 обрывов/10мин в наблюдениях; TTFB mid-позиции 3.5–5.0s | ENVIRONMENT_DEGRADED (владелец инфраструктуры — GMKtec DevOps) |
| E3 browser-level app-error при server-side cut | ACCEPTED_LIMITATION (Chromium resume; слои покрытия описаны) |
| FR-11 двухаккаунтность, Android real-WebView | BLOCKED_OWNER |
| Worker B Cloudflare TLS | EXTERNAL_INFRASTRUCTURE (не чинить) |
| albom-check workflow-теста падал на не-альбомном проде | PRODUCT-adjacent TEST_DEFECT — исправлен `37c183f` |