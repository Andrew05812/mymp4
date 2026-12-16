# MYMP4 3.14.3 — финальный отчёт

Ветка: `fix/3.14.3-security-stream-acceptance` → `main`.

**SHA-разделение (closeout-корректировка; проверить `git rev-parse` перед
любой ссылкой):**

| Роль | SHA | Пояснение |
|---|---|---|
| `release_code_commit` | `16e2579` | код+версия 3.14.3+docs §9 |
| `production_commit` | `16e2579` | на проде установлен РОВНО этот коммит |
| `test_fix_commit` | `37c183f` | workflow E2E album-check (docs/тесты, не runtime) |
| `documentation_commit` | `c93b38a` | final+deployment отчёты |
| `ci_fix_commit` | `d47ca58` | 7 Ruff-фиксов + 6 closeout-тестов + requirements.txt комментарий (единственный коммит closeout'а, затрагивающий runtime-ФАЙЛЫ — но поведение не меняет) |
| `ci_docs_commits` | `04656de`, `050d4aa`, `711afac` | ci-closeout.md и согласующие docs-правки |
| `last_ci_verified_head` | **`711afac16a104ab384cefb69809095c7ea5deca0`** — последний CI-проверенный HEAD ПЕРЕД этим документальным исправлением (run 49774028126, success, 10:21–10:25 UTC); SHA следующего docs-only коммита — в финальном отчёте | docs-only коммиты лежат поверх кодового baseline |

Три разных слоя (не смешивать):
- **последний подтверждённый кодовый baseline**: `16e2579` (= production);
  `d47ca58` — единственный позднейший commit, затрагивающий runtime-файлы
  (без изменения поведения);
- **docs-only коммиты**: `04656de`, `050d4aa`, `711afac` (+ этот);
- **production SHA**: `16e2579` — на сервере НЕ на `c93b38a`/`37c183f`/
  `050d4aa`/`711afac`; CI/docs-коммиты не деплоились и не создают
  деплой-событий.

Прод: развёрнут `16e2579`, служба active, healthz ok, telegram_connected=true.
Статус релиза: **DEPLOYED — ACCEPTANCE PENDING** (полный post-deploy workflow
E2E и новые stage-строки не проверены: путь к серверу деградировал;
см. deployment-report.md и ci-closeout.md §6).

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

| Интервал | Прод-замер (post 664, 7.08MB) — **семантика СТАРОГО формата 3.14.2** |
|---|---|
| route→auth→resolve→sem | ≈0–1ms (стабильно все замеры) |
| Telegram GetFile round-trip | 1.0s (near-end) … 5.0s (mid 1MB cold) |
| `first_chunk` → `first_http` (generator YIELD, НЕ ASGI send) | ≈0–1ms |
| **TTFB почти целиком** | **Telegram-side** (обоснованная интерпретация замеров 3.14.2; подтверждение ENVIRONMENT_DEGRADED) |

**NEW_STAGE_PRODUCTION_VERIFICATION = NOT_TESTED**: утверждение «backend
overhead 0–1 ms от первого Telegram-чанка до ASGI send» по prod-данным
этого окна НЕЛЬЗЯ делать — разница получена из замеров старой семантики
(generator yield), а `asgi_send` на проде ещё ни разу не логировался.
Новая схема имён (route_entry/auth_done/resolve_done/sem_acquired/
iter_created/first_await_start/first_telegram_chunk/first_yield/asgi_send)
задокументирована в ttfb-stage-semantics.md; новые строки появятся в
журнале после первого успешного стрима на 3.14.3 и подлежат проверке.

## 4. E2E по сценариям (2 полных прогона A–J + E3)

| Сценарий | Прогон 1 | Прогон 2 |
|---|---|---|
| A–C, E1 (401 auto-recovery), E2 (manual retry), F (ticket expiry+position), G1 (natural watchdog), G2 (synthetic), H, I, J | PASS (41/41) | PASS (41/41) |
| E3 mid-stream cut | **NOT_TESTED** (cut consumed=true, errEvents=0 — Chromium resume) | **NOT_TESTED** (то же) |

## 5. Наборы тестов (платформенные результаты НЕ смешиваются)

Базовый релизный прогон 3.14.3: **644 passed + 2 skipped** (Windows);
позже closeout добавил **+6 тестов** `test_ambiguous_send_3143.py` →
650 collected на Windows.

| Набор | Платформа | Результат | Код возврата |
|---|---|---|---|
| pytest Windows (релиз) | Windows py3.12 | 644 passed, 2 skipped | 0 |
| pytest Windows (после closeout-фиксов) | Windows py3.12 | 650 passed, 2 skipped | 0 |
| **GitHub CI backend (run 49699300359 на `04656de`)** | Linux runner, pytest 8.x | **648 passed + 4 skipped** (прогресс-маркеры; причины skips: не установлены по quiet CI logs) | 0 |
| **GitHub CI backend (run 49699992129 на `050d4aa`)** | Linux runner, pytest 8.x | **648 passed + 4 skipped** | 0 |
| **GitHub CI backend (run 49774028126 на `711afac`)** | Linux runner, pytest 8.x | **648 passed + 4 skipped, 0 failures** | 0 |
| pytest Linux Docker (bare deps, pytest 9.2.0) | Linux контейнер | 652 passed, 0 skipped | 0 |
| node frontend | — | 48/48 | 0 |
| password security | — | 66 | 0 |
| streaming | — | 76 | 0 |
| browser E2E ×2 (FakeClient) | Windows/Chromium | 41/41 ×2 | 0 |

Детали и наблюдение `SINGLE FAILURE OBSERVED — ROOT CAUSE /
REPRODUCIBILITY UNKNOWN` (единичный Docker-прогон с requirements-dev) —
`ci-closeout.md` §4–§5; НЕ назван flaky/race, причина и воспроизводимость
не установлены.

## 6. Прод

| Факт | Значение |
|---|---|
| production_commit | `16e2579dd072c8c9315591b8e4217f432ac34bd1` (РОВНО его; НЕ c93b38a/37c183f) |
| release_code_commit | `16e2579` |
| main_head_commit | актуальный — `ci-closeout.md` §3 (docs/test-коммиты поверх релиза; main ≠ prod) |
| Бэкапы | `tg-video-20261216-035347-pre3143.sqlite3` (integrity ok, schema 13) + `tg-video-code-pre3143-20261216-035347.tar` (git archive 57aa349) |
| Служба | active, NRestarts=0, healthz ok, telegram_connected=true, v=3.14.3 |
| Workflow E2E prod | функциональные проверки зелёные до сетевой деградации; полный прогон NOT_TESTED (ENVIRONMENT_DEGRADED) |
| TTFB-зонд | PASS по порогу (1MB 4.95s<8s); stage-строки 3.14.3 NOT_TESTED |

## 7. Остаточные проблемы (классификация)

| Проблема | Класс |
|---|---|
| CI на 16e2579/c93b38a падал на 7 ПРЕДсуществующих Ruff-диагностиках (те же на 57aa349/3.14.2), backend pytest не запускался — исправлено веткой closeout'а (см. ci-closeout.md) | PRODUCT_DEFECT (CI backlog) → FIXED |
| Полный post-deploy workflow-прогон и stage-строки 3.14.3 на проде не выполнены: SSH/туннель к серверу нестабильны (4+ окна деградации по 10–20 мин; API 30s timeout в одном окне). Исторический факт: 22/23 до исправления album-check (37c183f) — НЕ доказывает 23/23 после него | ENVIRONMENT_DEGRADED |
| Flowseal churn 18–59 обрывов/10мин в наблюдениях; TTFB mid-позиции 3.5–5.0s | ENVIRONMENT_DEGRADED (владелец инфраструктуры — GMKtec DevOps) |
| E3 browser-level app-error при server-side cut | ACCEPTED_LIMITATION (Chromium resume; слои покрытия описаны) |
| FR-11 двухаккаунтность, Android real-WebView | BLOCKED_OWNER |
| Worker B Cloudflare TLS | EXTERNAL_INFRASTRUCTURE (не чинить) |
| albom-check workflow-теста падал на не-альбомном проде | PRODUCT-adjacent TEST_DEFECT — исправлен `37c183f` |