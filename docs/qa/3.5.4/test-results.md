# 3.5.4 · Результаты тестов (mymp4)

## Сводка (все зелёные, 0 regressions)

| Набор | Среда | Команда | Результат |
|---|---|---|---|
| Frontend unit (node) | Windows | `.venv/Scripts/python -m node tests/ui-ops.test.mjs` | **16/16** |
| Backend (pytest) | Windows | `python -m pytest -q` | **130/130** |
| Interakive UI (Playwright/Chromium) | Windows, fixture `:8091` | `tests/e2e/interactive_354.py` | **11/11** |
| Source-sync (P3, B-8) | Windows, тестовая БД | `tests/e2e/source_sync_354.py` | **10/10** |
| Performance (P2) | Windows, локаль + публичный | `tests/e2e/perf_354.py` | замерено (см. `performance.md`) |

## Детали

- **node 16/16** — включая обновлённый `tgvQueueSummary` (4 чипа), `tgvStatGrid`,
  `tgvRenderQueue` (pause-статус в строке), backup-render.
- **pytest 130/130** — API-контракты, pause, monitoring, D6-логика категорий. Изменения
  frontend не тронули API; 0 regressions.
- **Interactive 11/11** — реальный Chromium: фильтры, empty-state, пауза/resume через
  модалку (с проверкой БД), создание категории, поиск, быстрые табы. 0 console error,
  0 failed requests, 0 5xx.
- **Source-sync 10/10** — оба write/read-пути (бот + Mini App) на одной БД: согласованность,
  idempotency (см. `source-sync.md`).
- **Performance** — локаль 0.24 с / публичный 1–1.6 с; 22 с не воспроизводится
  (см. `performance.md`).

## Артефакты

- `curated/` — отобранные скриншоты (до/после, состояния) + JSON-отчёты
  (`interactive.json`, `perf.json`, `source-sync.json`, `explore-baseline.json`).
- Полный сырой набор — в `.qa-runtime/` и `docs/qa/3.5.4/{visual,interactive,perf,source-sync}/`
  (гитигнорится, как в 3.5.2/3.5.3).

## Разделение окружений

- **Windows (Chromium)**: весь UI-аудит + интерактив + source-sync + локальный perf —
  против реального приложения (fixture), не production.
- **Публичный**: 4 прогона реального публичного URL (read-only).
- **Production**: до деплоя не тронут; после — см. `final-report.md`.
- **Реальный Telegram-клиент**: не требуется для frontend-изменений (WebApp-логика
  верифицирована в Chromium-эмуляции).
