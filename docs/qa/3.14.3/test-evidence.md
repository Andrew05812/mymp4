# 3.14.3 — доказательства тестов (команды, коды возврата, счётчики)

Все прогоны выполнены 17.12.2026 на локальной машине (Windows), если не
сказано иное. Команды точные — воспроизводимые.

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

## Честные оговорки

- Fixture-браузерные прогоны доказывают поведение приложения+браузера, НЕ
  поведение реального Telegram (FakeClient под FastAPI).
- Прод-приёмка 3.14.3 в это окно: недоступность сервера по SSH
  (production-ttfb-analysis.md) → NOT_TESTED, см. там журнал попыток.
- Один зелёный прогон ≠ стабильность: E2E прогнан дважды, pytest —
  на двух ОС, партия password-тестов изолированно и в полном прогоне.