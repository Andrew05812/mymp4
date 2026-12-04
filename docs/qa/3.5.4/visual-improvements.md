# 3.5.4 · P1 визуальные улучшения

## Что изменено (код)

| Файл | Изменение | Зачем |
|---|---|---|
| `static/ui-ops.js` | `tgvQueueSummary()` — строка из 4 чипов-суммаров вместо 3×3 grid карточек | P1.1: 9 карточек занимали весь экран; состояние задачи и так в её строке |
| `static/ui-ops.js` | Pill целостности на последней backup-копии (`✓ intact` / `integrity?`) | P1.3: было `integ`-значение без визуального индикатора |
| `index.html` | `.statgrid` адаптивная: `repeat(6,1fr)` при ≥600px, `repeat(3,1fr)` иначе; `.qsummary/.qchip` | P1.2/P1.5: 6 stat-карточек в ряд на десктопе; чипы summary |
| `tests/ui-ops.test.mjs` | тест `tgvQueueSummary` под новую структуру | регрессия |

## До / после

| Скрин | До | После |
|---|---|---|
| Queue 390px | `curated/queue-before-390.png` | `curated/queue-after-390.png` |
| Sources 390px (mobile) | `visual/390x844_light_srcs.png` | `curated/sources-390.png` |
| Sources 1280px dark (desktop) | `visual/1280x800_dark_srcs.png` | `curated/sources-1280-dark.png` |
| Sources 320px (narrow) | — | `curated/sources-320-narrow.png` |
| Backups 390px | `visual/390x844_light_backup.png` | `curated/backup-integrity-390.png` |

## Ожидаемый эффект

- **Queue**: мгновенный обзор (4 числа: Всего / Очередь / Проблемы / Готово) без
  прокрутки 9 карточек; «проблемы» подсвечивается, когда есть failed/interrupted/paused.
- **Sources/Monitoring**: 6 метрик в один ряд на планшете/десктопе → меньше вертикального
  прокрутка; на мобильном 2 ряда по 3.
- **Backups**: целостность последней копии видна одним взглядом.
- **Общее**: меньше визуального шума, лучше плотность информации, сохраняется mobile-first.

## No-regressions

- node-тесты: **16/16** (включая обновлённый `tgvQueueSummary`).
- pytest: **130/130** (API-контракты не тронуты).
- Интерактив: 11/11, 0 console error, 0 failed requests, 0 5xx.
- Семантика статусов/чисел не менялась — только presentation.
