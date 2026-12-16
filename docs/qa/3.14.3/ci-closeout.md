# 3.14.3 — CI closeout (fix/3.14.3-ci-docs-closeout)

Задача: устранить 7 ПРЕДсуществующих Ruff-диа diagnostic, добиться полного
success GitHub Actions, согласовать документацию 3.14.3. БЕЗ деплоя, БЕЗ
смены версии (остаётся 3.14.3), БЕЗ изменения runtime-поведения.

## §1 Baseline CI (проверено независимо, 16.12.2026)

Инструмент: `gh run list/view --repo Andrew05812/mymp4`.

| Commit | Run | Python backend job | Frontend job | Где failure | Backend pytest |
|---|---|---|---|---|---|
| `16e2579` (release) | 49687665906 | failure | success | шаг **Ruff** | SKIPPED (шаг не выполнялся) |
| `c93b38a` (docs) | 49692766508 | failure | success | шаг **Ruff** | SKIPPED |
| `57aa349` (baseline 3.14.2) | 49655337524 | failure | success | шаг **Ruff** | SKIPPED |

Workflow: `.github/workflows/ci.yml` — jobs `backend` (checkout → setup
Python 3.12 → pip install requirements-dev.txt → `ruff check app/ app.py` →
`pytest tests/ -q`) и `frontend` (node 22 → `node --test` ui-logic +
ui-ops). Раннер bash -e → ненулевой Ruff останавливает job ДО pytest.
Ruff в CI: `ruff>=0.5,<1` (requirements-dev.txt) → resolves к 0.17.x.

**Те же 7 диагностик присутствуют на baseline 3.14.2** (`57aa349`, строки
ops.py сдвинуты: 154/1297/1492/1817 vs 205/1370/1565/1894) → это
предсуществующий CI backlog, а не регрессия 3.14.3.

Семь диагностик (run 49692766508): UP031 ops.py:205; F401 ops.py:1370;
I001 ops.py:1565; UP041 ops.py:1894; UP037 media_stream.py:181; UP037
media_stream.py:182; SIM103 processor.py:39.

## §2 Исправления (контролируемые, без --fix на всём проекте)

| Rule | File | Фикс | Эквивалентность доказана |
|---|---|---|---|
| UP031 | app/api/ops.py `_fmt_stages` | `"%s=+%.0f" % (k,v)` → `f"{k}=+{v:.0f}"` | k=str, v=float; `%.0f` и `:.0f` — одинаковое round-half-even, литерал `+` и поведение отрицательных идентичны; тест `test_fmt_stages_renders_numeric_only` (test_stages_3142) зелёный |
| F401 | app/api/ops.py `get_post` | удалён неиспользуемый `from app.core import post_render` | в scope имя не используется (рендер идёт через `_post_rendered_caption`); тесты `/api/posts/{id}` зелёные |
| I001 | app/api/ops.py frame-regen | блок двух `from app.core import media_cache` / `as _mc_regen` переставлен (комментарий над блоком) — ОБА импорта реально используются (SourceGone ловится под каждым alias) | ничего не удалено/объединено; targeted-регресс green |
| UP041 | app/api/ops.py | `except asyncio.TimeoutError` → `except TimeoutError` | Python ≥3.11: это ОДИН И ТОТ ЖЕ класс (alias); `wait_for` кидает его же; CI/prod — 3.12; комментарий добавлен; тесты sem-timeout 503 зелёные |
| UP037 | app/core/media_stream.py (stages) | кавычки убраны из `dict \| None` | `from __future__ import annotations` в файле → аннотации ленивые; публичная совместимость kwargs не менялась |
| UP037 | app/core/media_stream.py (t_route) | кавычки убраны из `float \| None` | то же |
| SIM103 | app/core/processor.py `_ambiguous_send_error` | `if isinstance(exc, ServerError): return True / return False` → `return isinstance(exc, ServerError)` | unsafe fix ПРИМЕНЁН ТОЛЬКО после ручной проверки: (1) все guards ВЫШЕ не тронуты (FloodWait→False первым); (2) FloodWaitError MRO = FloodError→RPCError, НЕ ServerError (проверено live); (3) isinstance() возвращает bool → тип результата идентичен; (4) матрица исключений (FloodWait/Timeout/Connection/ServerError+subclass/ValueError/OSError/Exception) prove-ена эквивалентной старой if/return; (5) добавлен постоянный тест `tests/test_ambiguous_send_3143.py` (6 тестов, включая MRO-страховку) |

`ruff check app/ app.py` → **All checks passed, RC=0** (ruff 0.17.6).
`ruff check tests/` → 194 diagnostics — ПРЕДсуществующие, ВНЕ CI-критерия
(workflow проверяет только app/ app.py); не тронуты намеренно (минимальность).

## §3 Targeted regression (16.12.2026, локально)

Команда: pytest над `test_ambiguous_send_3143, test_stages_3142,
test_stages_3143, test_media_stream_3120, test_stream_reliability_3140,
test_media_stream_20261211, test_fixture_iter_download_3142,
test_password_hashing_policy_3143, test_auth_api_3140,
test_auth_mgmt_3140, test_queue, test_notify, test_topics_processor` →
**144 passed, 0 failed, RC=0**.

Покрытые области: _fmt_stages/stages-диагностика; Argon2 503 +
set/change/verify; Range/offset/chunks/iterator/first await/first chunk/
StreamIncomplete/close/exception propagation; ambiguous-классификация
(FloodWait/timeout/ServerError), queue delivery_unknown recover/verify,
topics-processor. Поведенческих изменений нет — только форма кода.

## §4 Полный регресс после фикса (16.12.2026, локально)

| Suite | Команда | Passed | Failed | Skipped | Exit code |
|---|---|---:|---:|---:|---:|
| Ruff (CI-критерий) | `ruff check app/ app.py` (0.17.6) | — | 0 diagnostics | — | 0 |
| Python backend (Windows) | `.venv/Scripts/python.exe -m pytest tests/ -q -p no:warnings` | 650 | 0 | 2 | 0 |
| Python backend (Linux Docker, bare deps: pytest 9.2.0) | `docker run --rm -v .../mymp4:/app mp4linux-base:latest ... pytest tests/ -q -p no:warnings` | 652 | 0 | 0 | 0 |
| Python backend (Linux Docker, requirements-dev = pytest 8.x как в CI) | тот же образ, `pip install -r requirements-dev.txt`, `pytest -rs` | 651 | **1** | 0 | 1 — СМОТРИ наблюдение ниже |
| Frontend (точные команды CI) | `node --test tests/frontend/ui-logic.test.js` + `node --test tests/ui-ops.test.mjs` | 23 + 20 | 0 | 0 | 0 |
| Browser E2E | НЕ перезапускались (фиксы не затрагивают браузерный путь; последние результаты 41/41 ×2 от 16.12.2026 — test-evidence.md) | — | — | — | NOT_RUN |
| GitHub Actions (main) | см. §5 | — | — | — | см. §5 |

650 = 644 (релизный регресс 3.14.3) + 6 новых ambiguous-тестов closeout'а.
**Пропуски РАЗНЫХ платформ не смешиваются:** Windows 2 skip = оба
«asyncio add_signal_handler is POSIX-only» (test_startup_shutdown.py:244,
test_telegram_resilience_20261212.py:180 — воспроизведено `pytest -rs`).
Linux Docker (bare deps) = 0 skip (сигнальные тесты исполняются, ffmpeg в
образе есть).

> **Наблюдение — `SINGLE FAILURE OBSERVED — ROOT CAUSE / REPRODUCIBILITY
> UNKNOWN`** (вне scope docs-only задачи; строго по имеющимся фактам):
> один локальный Linux Docker-прогон с requirements-dev (pytest 8.x) дал
> 1 failed — `sqlite3.InterfaceError` в `password_auth.is_allowed` при
> вызове из thread-pool (`miniapp_bot._verify` через concurrent.futures).
> Факты: GitHub CI с аналогичным requirements-dev прошёл; Windows и
> Docker + pytest 9.2.0 прошли. Причина НЕ установлена; воспроизводимость
> НЕ установлена. Это НЕ назвается подтверждённым flaky-тестом и НЕ
> доказанным race condition. Runtime-код в рамках этой задачи не
> изменялся; наблюдение сохранено для отдельной технической задачи.

FR-01…FR-11,
схема SQLite (v13), политика Argon2id, стриминг, queue delivery, albums,
account management, frontend — не затронуты (diff: ops.py/media_stream.py/
processor.py — только форма; requirements.txt — комментарий; docs; tests).

## §5 GitHub Actions — финальное состояние (ФАКТ)

**CI (GitHub Linux) — ОТДЕЛЬНО от локальных Windows/Docker результатов.**

| Run | SHA | Ruff | Backend pytest (прогресс-маркеры в логе) | Frontend | Итог |
|---|---|---|---|---|---|
| [49699300359](https://github.com/Andrew05812/mymp4/actions/runs/49699300359) | `04656de5eab6f7b482074467daec1e55c098b75c` | **SUCCESS** («All checks passed!», 02:11:53 UTC) | **реально запущен** (не skipped): 652 маркера = **648 `.` + 4 `s`, 0 F/E**; шаг exit 0 | **success** (23/23 + 20/20) | **success** |
| [49699992129](https://github.com/Andrew05812/mymp4/actions/runs/49699992129) | `050d4aa7b18ee7446c9617752e6821c19d3867cc` | **SUCCESS** | **реально запущен**: те же 652 маркера = **648 `.` + 4 `s`, 0 F/E** | **success** | **success** |
| [49774028126](https://github.com/Andrew05812/mymp4/actions/runs/49774028126) | `711afac16a104ab384cefb69809095c7ea5deca0` | **SUCCESS** | **реально запущен, exit 0**: 648 passed + 4 skipped, 0 failures (648 `.` + 4 `s`, 0 F/E) | **SUCCESS** | **SUCCESS** (push, 16.12.2026 10:21:55–10:25:01 UTC) |

Хронология всех трёх успешных запусков (все — ветка main, event push):
`04656de` 02:11 UTC → `050d4aa` 02:16 UTC → `711afac` 10:21 UTC. Каждый
запуск: Ruff SUCCESS → backend pytest РЕАЛЬНО запущен (648+4s) → frontend
SUCCESS → workflow SUCCESS.

> Корректировка этой редакции: ранее здесь стояло «652 = 650 passed +
> 2 skipped (совпадает с локальным прогоном)» — это НЕВЕРНО для CI.
> Фактические прогресс-маркеры ВСЕХ трёх CI-run'ов: 648 passed +
> **4 skipped**. «650/2skip» — результат ЛОКАЛЬНОЙ Windows-среды и в CI
> не записывается.

**Причины 4 CI-пропусков:** `4 skipped, причины не установлены по
доступным quiet CI logs. Не установлено, какие именно тесты пропущены и
почему.` — workflow выполняет `pytest tests/ -q` БЕЗ `-r` флага, поэтому
секция short-test-summary (с причинами) в логе отсутствует; итоговая
сводка-строка в выгруженный лог не попала (обрыв на warnings summary).
Попытки воспроизведения НЕ сошлись: Linux Docker + pytest 9.2.0 → 652
passed / 0 skipped; Linux Docker + requirements-dev (pytest 8.x) → 0
skipped (но 1 single failure — см. наблюдение в §4). **Факт Windows-прогонов
оставлен отдельно и НЕ переносится на GitHub Linux CI:** в Windows
известны 2 skip'а (POSIX-only signal handlers) — они исполняются на Linux,
к 4 CI-пропускам отношения не имеют.

Этот docs-only коммит создаёт следующий прогон на обновлённом main — его
статус подтверждён в финальном отчёте (изменения docs-only, на результат
CI влиять не могут).

## §6 Оставшаяся production acceptance (отдельный пункт закрытия эксплуатации)

Production: `16e2579` (3.14.3), active, healthz ok, telegram_connected=true,
NRestarts=0. **НЕ выполнялся и не выполняется в этой задаче.** Осталось
(когда сервер доступен; статус сейчас NOT_TESTED / ENVIRONMENT_DEGRADED):

1. Fresh initData (серверный генератор, удалить после использования);
2. Production workflow E2E на post 664;
3. Целевой результат 23/23 (после фикса 37c183f album-check);
4. Read-only TTFB probe;
5. Проверка новых `stages=...asgi_send` строк в журнале
   (NEW_STAGE_PRODUCTION_VERIFICATION = NOT_TESTED);
6. Сверка production SHA и версии (healthz / index.html v=3.14.3).

Исторический факт сохраняется: 22/23 до фикса album-check; фикс 37c183f
НЕ доказывает 23/23 после него.