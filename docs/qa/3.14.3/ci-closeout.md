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
| Python backend (Linux Docker) | `docker run --rm -v .../mymp4:/app mp4linux-base:latest ... pytest tests/ -q` | все | 0 | 2 | 0 |
| Frontend (точные команды CI) | `node --test tests/frontend/ui-logic.test.js` + `node --test tests/ui-ops.test.mjs` | 23 + 20 | 0 | 0 | 0 |
| Browser E2E | НЕ перезапускались (фиксы не затрагивают браузерный путь; последние результаты 41/41 ×2 от 16.12.2026 — test-evidence.md) | — | — | — | NOT_RUN |
| GitHub Actions (main) | см. §5 | — | — | — | см. §5 |

650 = 644 (регресс 3.14.3) + 6 новых ambiguous-тестов. FR-01…FR-11,
схема SQLite (v13), политика Argon2id, стриминг, queue delivery, albums,
account management, frontend — не затронуты (diff: ops.py/media_stream.py/
processor.py — только форма; requirements.txt — комментарий; docs; tests).

## §5 GitHub Actions — финальное состояние (ФАКТ)

Run [49699300359](https://github.com/Andrew05812/mymp4/actions/runs/49699300359)
для SHA `04656de5eab6f7b482074467daec1e55c098b75c` (main, push 16.12.2026 02:11 UTC):

| Элемент | Результат |
|---|---|
| Ruff (шаг) | **SUCCESS** — «All checks passed!» (02:11:53 UTC) |
| Backend tests (шаг) | **реально запущен** (не skipped), 9×72+4 = **652 collected** = 650 passed + 2 skipped (совпадает с локальным прогоном), шаг exit 0 |
| Frontend (job) | **success** (23/23 ui-logic + 20/20 ui-ops) |
| Итог workflow | **conclusion = success** (оба job success) |

Данный docs-коммит (§5 заполнен) создаёт ещё один прогон на обновлённом
main — его статус подтверждён в финальном отчёте closeout'а; изменения
cosметичны (docs-only) и на результат CI влиять не могут.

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