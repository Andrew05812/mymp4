# 3.14.1 — Test Evidence (§7 задания)

Полная регрессия 3.14.1 на baseline-коме + все коммиты волны. Каждый слой
запускался отдельно; «слабых» проверок (presence/200-only) в новых тестах нет.

## Слой 1 — Python unit/integration (Windows, локально)

Команда: `.venv/Scripts/python.exe -m pytest -p no:warnings`

**Результат: 591 passed, 2 skipped** (baseline 3.14.0 = 581 passed,
2 skipped; +10 новых `tests/test_editor_entities_3141.py`).
Время прогона: ~6 мин.

Найдено и исправлено в ходе прогона: `tests/test_api_370.py` FakeClient
не принимал новые send-kwargs (`parse_mode`/`formatting_entities`) →
два custom-forward теста падали в delivery_unknown; fake переведён на `**kw`
(коммит `94c6165`). Это дефект фейка, не продукта.

## Слой 2 — Linux-регрессия (Docker, mp4linux-base)

Команда:
`docker run --rm -v <repo>:/app mp4linux-base:latest bash -c "... pytest -q -p no:warnings"`

**Результат: EXIT=0** (полный набор; summary-строка в образе не печатается —
EXIT-код авторитетен).

Замечания:
- Первый прогон: 1 fail — `test_editor_counter_counts_code_points` требовал
  `node`, которого в Linux-образе нет → тест переработан (статическая
  проверка JS + python-семантика всегда; node — опционально, коммит `95217af`).
- Один прогон: флак `test_queue.py::test_tasks_run_in_parallel_via_gather`
  под нагрузкой всего набора; изолированно и в полном повторном прогоне — зелёный.
  Тайминг-зависимый тест 3.12.x, к изменениям 3.14.1 не относится.

## Слой 3 — Frontend (node --test)

Команда: `node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs`

**Результат: 48 tests, 48 pass, 0 fail.**

## Слой 4 — Browser E2E (Playwright Chromium, реальное приложение)

Скрипт: `tests/e2e/e2e_3141_reliability.py` (фазы A–J, 28 проверок).
Fixture-app (`tests/e2e/fixture_app.py`) + вторая fixture с
`MEDIA_TICKET_TTL=6` для фазы F. Вердикт: `qa-artifacts/3141/browser_e2e_verdict.json`
(локально, gitignored).

**Результат: ok=true, 28/28, phase_errors=[], RC=0.**

Проверки: `net_offline_banner`, `net_online_banner_hidden`,
`net_online_tab_refreshed`, `diag_recorded_net`, `diag_recorded_api`,
`diag_no_secrets`, `slow_net_loaded`, `seek_new_request`,
`seek_playback_alive`, `media_break_recovery`, `ticket_auto_reissue`,
`stall_watchdog_state`, `stall_watchdog_recovers`, `editor_reopen_clean`,
`first_byte_before_full`, `close_pauses_video`, `close_stops_requests`,
`tab_switch_no_errors`, + 10 password-UI проверок (set/change/gate/revoke).

Разделение слоёв (требование §5): генератор-стриминг доказан pytest-тестами
(слой 1), браузерный плейер — слоем 4; ни один слой не выдаётся за другой.

## Слой 5 — сохранность данных / БД

- Схема: без изменений (v13); 3.14.1 — только аддитивные env-knob и UI/API
  без миграций. Миграций нет → проверка на копии prod-бэкапа не требуется,
  но pre-deploy backup всё равно выполняется (гейт §9).
- Post/queue preservation: browser E2E работает на throwaway workdir;
  prod-данные не затрагивались тестами. Prod-проверка после деплоя:
  smoke + workflow E2E (см. final-report.md).

## Нагрузочные проверки

- Скорость поиска: существующий perf-guard (медиана-из-5 @75мс) входит в
  pytest — зелёный в полном прогоне.
- Синтетические 500/5k/50k постов: отдельный нагрузочный прогон в 3.14.1 **не
  выполнялся** (в 3.12.x набор тестов поиска покрывает фильтрацию/ранжирование);
  честно отмечено как остаток.

## Итог

| Слой | Результат |
|---|---|
| Windows pytest | 591 passed, 2 skipped |
| Linux Docker pytest | EXIT=0 |
| Frontend node | 48/48 |
| Browser E2E | 28/28, RC=0 |
| Дефекты, найденные регрессией | 2 (оба — в тестовых фейках/окружении, не в продукте), исправлены |