# 3.14.3 — доказательства тестов (команды, коды возврата, счётчики)

Все прогоны выполены **16.12.2026** (локальная машина, TZ +0300), если не
сказано иное. Команды точные — воспроизводимые.

> Корректировка closeout'а: в первой редакции этого файла стояла дата
> 17.12.2026 — она неверна. Фактические даты подтверждены по mtimes
> артефактов и timestamp'ам CI/коммитов (все — 16.12.2026):

| Слой прогонов | Фактическая дата/время (доказательство) |
|---|---|
| pytest Windows (полный) | 16.12.2026, до 00:50 MSK (сессия; закоммичено в 16e2579 в 03:53) |
| pytest Linux Docker | 16.12.2026, та же сессия |
| node frontend 48/48 | 16.12.2026, та же сессия |
| browser E2E run1 | 16.12.2026 01:32 MSK (mtime `qa-artifacts/3143_browser_e2e_run1.json`) |
| browser E2E run2 | 16.12.2026 01:38 MSK (mtime `qa-artifacts/3143_browser_e2e_run2.json`) |
| CI (GitHub Actions), до closeout'а | 16.12.2026 00:53 / 01:12 / 01:26 **UTC** (runs 49687665906 / 49690650680 / 49692766508; все — failure на Ruff) |
| CI (GitHub Actions), GREEN после closeout'а | 16.12.2026 02:11 / 02:16 / 10:21–10:25 **UTC** (runs 49699300359 на `04656de`, 49699992129 на `050d4aa`, 49774028126 на `711afac` — все success; backend pytest РЕАЛЬНО запущен: 648 `.` + 4 `s`, 0 F/E — детали и причины skips в `ci-closeout.md` §5) |

Платформенные результаты CI НЕ смешиваются: GitHub Linux CI = **648 passed
+ 4 skipped** (причины skips не установлены по quiet CI logs); Windows
локально = **650 passed + 2 skipped** (оба — POSIX-only signal handlers);
Docker bare-deps (pytest 9.2.0) = **652 passed / 0 skipped**. Каждый
результат принадлежит своей среде.
| прод-зонд TTFB | 16.12.2026 03:50–03:51 MSK (mtime `qa-artifacts/3143_prod_probe.json` + journal `03:50:59…03:51:23`) |
| деплой 3.14.3 | 16.12.2026 03:55 MSK (journal restart `03:55:10`, startup complete `03:55:40`) |

Прогонов с недостоверно неизвестной датой нет. Results ниже не менялись —
исправлена только дата.

## §2 Argon2id fail-closed

| Набор | Команда | Результат |
|---|---|---|
| Новая политика | `.venv/Scripts/python.exe -m pytest tests/test_password_hashing_policy_3143.py -q -p no:warnings` | **9/9 passed** |
| Парольная регрессия (5 файлов) | pytest tests/test_password_auth.py tests/test_auth_mgmt_3140.py tests/test_auth_api_3140.py tests/test_auth.py tests/test_374_auth.py | **57 passed** |

## §3 Stage-диагностика

| Набор | Результат |
|---|---|
| tests/test_stages_3143.py | **7/7 passed** |
| tests/test_stages_3142.py (обновлён под новые имена) | 3 passed |
| Стриминговый набор (stages_3142+3143, media_stream_3120, stream_reliability_3140, media_stream_20261211, fixture_iter_download_3142) | **76 passed** |

## §4 Браузерный E2E (Playwright + Chromium, fixture-приложение)

Команда: `.venv/Scripts/python.exe tests/e2e/e2e_3141_reliability.py --port 8099 --video-file "C:/Users/Andre/AppData/Local/Temp/e2e-3141.webm"`

| Прогон | Результат | ok | phase_errors | E3 |
|---|---|---|---|---|
| Полный A–J №1 (qa-artifacts/3143_browser_e2e_run1.json) | **41/41 чеков** | true | пусто | NOT_TESTED (cut consumed=true, errEvents=0) |
| Полный A–J №2 (qa-artifacts/3143_browser_e2e_run2.json) | **41/41 чеков** | true | пусто | NOT_TESTED (cut consumed=true, errEvents=0) |

E3 исполняется, но записан как NOT_TESTED на уровне app-error: серверная
обрезка transfer'а происходит (окно фактуры потреблено), Chromium
прозрачно резюмирует обрезанное тело собственными Range-повторами —
доказательства в `detail.midstream_NOT_TESTED` и
e2e-quality-review.md §4.2. Pass/fail чеки E3 отсутствуют намеренно.

## §8 Полный регресс

| Слой | Команда | Результат |
|---|---|---|
| Windows pytest (полный) | `.venv/Scripts/python.exe -m pytest -q -p no:warnings` | **644 passed, 2 skipped**, EXIT=0 (5m25s) |
| Linux Docker pytest (полный) | `docker run --rm -v .../mymp4:/app mp4linux-base:latest bash -c "... pytest -q ..."` | **EXIT=0** (все тесты, tail: 100% dots) |
| Node frontend | `node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` | **48/48 pass, 0 fail** |
| Браузерный E2E ×2 | (таблица выше) | 41/41 ×2, ok=true |

Замечание: known-flaky `test_queue.py::test_tasks_run_in_parallel_via_gather`
на этот раз зелёный в обоих полных прогонах.

## §7 Парольная поверхность (после §2)

57 + 9 тестов зелёные (см. выше). Дополнительно в API-фазе 1 подпроцессного
теста проверено: тело ответа 503 без утечек, лог приложения без пароля/хеша,
БД без записи хеша при отказе. Реальный прод-пароль НЕ создавался и НЕ
изменялся (на проде пароль отсутствует).

## CI-closeout (16.12.2026, после исправления Ruff — см. ci-closeout.md)

Полный повторный регресс после Ruff-фиксов (локально, 16.12.2026):
см. таблицу в `ci-closeout.md` §4. GitHub Actions на актуальном main:
см. `ci-closeout.md` §5 (тот же документ — единый источник).

## Честные оговорки

- Fixture-браузерные прогоны доказывают поведение приложения+браузера, НЕ
  поведение реального Telegram (FakeClient под FastAPI).
- Прод-приёмка 3.14.3 в это окно: недоступность сервера по SSH
  (production-ttfb-analysis.md) → NOT_TESTED, см. там журнал попыток.
- Один зелёный прогон ≠ стабильность: E2E прогнан дважды, pytest —
  на двух ОС, партия password-тестов изолированно и в полном прогоне.