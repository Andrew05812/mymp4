# Финальный отчёт QA — 3.5.1 (MY SW BOT)

**Дата:** 2026-12-02
**Стек:** GMKtec K12 (mysw), Docker Compose QA (`deploy/qa/`), изолированный fixture-бэкенд (реальный `build_app()` + SQLite + fixture bot token), Playwright Chromium, noVNC.
**Цель:** проверить 3.5.1 до production — реальные пользовательские сценарии Mini App, UX/визуальные свиты, краевые случаи; найти и исправить root-cause дефекты; зафиксировать регрессии.

## Результаты прогонов (финальные)

| Свит | Результат | Примечание |
|---|---|---|
| pytest (unit/API, без e2e) | **123/123** | включая 3 новых регрессии D7 |
| user_session (глубокий пользовательский E2E) | **25/25** | session-7-user; console errors: 1 → 0 после favicon-фикса (session-10) |
| ux_qa (матрица 320–768px) | **49/49** | диалоги, формы, ошибки сети, стат-строка D4 |
| visual_qa (8 viewport × light/dark + потоки) | **219/219**, 89 скриншотов | |
| edge_session (краевые сценарии) | **16/16** | console 0, failed requests 0 |

QA выполнялся исключительно на изолированном стеке: production-данные, production-БД,
production-объёмы, реальные очереди, секреты и реальный Telegram в прогоне не участвовали.

## Дефекты (полный реестр — `defects.md`)

**Закрыты с фиксами (9):**
- **D1 (API):** `/api/refresh` не регистрировался в `build_app` — перенос в `build_app` (commit `50b145e`).
- **D2 (UI):** склонения счётчиков — корректные русские формы (commit `50b145e`).
- **D3 (UI):** bulk-кнопки переносились на 390px — CSS (commit `50b145e`), регрессия в ux_qa.
- **D4 (UI):** стат-строка очереди обрезалась на 390px — CSS + новая проверка ux_qa.
- **D7 (API/бэкенд, ключевой):** `RuleStore.global_config()` не читал обратно 5 сохранённых
  полей (`include_keywords`, `exclude_keywords`, `keyword_mode`, `caption_mode`, `caption_template`)
  — глобальные правила фильтрации фактически не работали. Фикс в `app/core/rules.py`,
  TDD-регрессии (red → green), E2E-шаг с жёстким условием.
- **D8 (тест):** E2E восстанавливал не тот источник — точное восстановление по заголовку.
- **D9 (UI, оборона):** `openDialog` в `static/ui-ui.js` больше не складывает диалоги
  (повторный запрос резолвится как отмена) — закрывает риск «зависшего» confirm.
- **D10 (UI):** favicon 404 — `<link rel="icon" href="data:,">`, console errors в E2E: 0.
- **D11 (UI):** валидация длины имени категории в UTF-16-юнитах против кодовых точек бэкенда —
  `Array.from(name).length` (совпадение с Pydantic `max_length=100`).

**Наблюдения (2):** D5 (семантика «Повторить ошибки (N)» — не баг), D6 (дубликат пары
имя/тема категории — кандидат на валидацию в будущих версиях).

**Тест/окружение (2):** D13 (edge-тест: скрытая секция категорий + неверная вкладка),
D14 (параллельные внешние прогоны QA-стека; правило: один прогон на стек).

## Изменённые файлы

Продукт:
- `app/core/rules.py` — D7.
- `index.html` — D4 (CSS), D10 (favicon), D11 (кодовые точки).
- `static/ui-ui.js` — D9 (оборона диалогов).

Тесты:
- `tests/test_rules.py` — 3 регрессии D7.
- `tests/test_api.py` — уточнения под fixture.
- `tests/e2e/user_session.py` — новый глубокий пользовательский E2E (25 шагов), точные цели (D8).
- `tests/e2e/edge_session.py` — новый краевой свит (16 шагов), фиксы D13.
- `tests/e2e/ux_qa.py`, `tests/e2e/visual_qa.py` — базовый URL из `QA_APP_URL`, новая D4-проверка.

QA-инфраструктура:
- `deploy/qa/docker-compose.yml`, `deploy/qa/Dockerfile.app`, `deploy/qa/run_*.sh` — воспроизводимый QA-стек.

Документация:
- `docs/qa/3.5.1/`: `environment.md`, `scenarios.md`, `defects.md`, `iterations.md`,
  `curated/` (ключевые артефакты + отчёты свитов). Массовые прогоны (session-*, ux/, visual/)
  исключены из Git через `.gitignore`, лежат локально на сервере.

## Production-статус (завершено)

- Коммит `4924b7e` опубликован в `origin/main`.
- `tg-video.service` перезапущен (PID 69222, 22:29:53), журнал чистый.
- `http://127.0.0.1:8080/healthz` → `{"status":"ok","telegram_connected":true}`.
- Tailscale Funnel → `healthz` ok; публичный Mini App (Cloudflare Worker) → HTTP 200.
- Откат не потребовался (без миграций схемы, без правок `.env` и данных).

## Оставшиеся вопросы

- D6: уникальность пары (имя, тема) категории — на будущую версию.
- D5: не требует действий (документировано).
- Массовые QA-артефакты (включая trace.zip/видео session-7, ~35M) — только локально на сервере;
  в Git — подвыборка `curated/`.
