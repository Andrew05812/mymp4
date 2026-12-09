# mymp4 3.9.0 — Visual QA (harness, метрики, артефакты)

Автоматический прогон Mini App на реальном Chromium (Playwright). Не «макет», а
рендер реальной страницы `http://127.0.0.1:8200/qa` (фикстура с FakeClient), где
измеряются **реальные** `getBoundingClientRect()`.

## Как

- **Скрипт:** `tests/e2e/visual_qa.py` (standalone). **Запуск:**
  ```bash
  .venv/Scripts/python.exe tests/e2e/fixture_app.py --port 8200 --workdir .qa390 &
  .venv/Scripts/python.exe tests/e2e/visual_qa.py --base http://127.0.0.1:8200 --out qa-artifacts/390-visual
  ```
- **Матрица 3.9.0:** **9 viewport × 2 темы (light/dark) × 8 вкладок**
  (sources, **posts**, queue, history, monitor, rules, backup, **accounts**) +
  сценарные «прогулки».
- **Viewport'ы** (`tests/e2e/telegram_mock.py` → `VIEWPORTS`, 3.9.0: 320/360/390/
  430/768/**1024**/1280/1440/**1920**):

  | name | width×height | mobile |
  |---|---|---|
  | 320x568-small | 320×568 | да |
  | 360x640-android | 360×640 | да |
  | 390x844-iphone14 | 390×844 | да |
  | 430x932-iphone-max | 430×932 | да |
  | 768x1024-tablet | 768×1024 | да |
  | 1024x768-tablet-land | 1024×768 | да |
  | 1280x800-desktop | 1280×800 | нет |
  | 1440x900-wide | 1440×900 | нет |
  | 1920x1080-fullhd | 1920×1080 | нет |

- В 3.9.0 **добавлены** вкладки **posts** (FR-09) и **accounts** (FR-11) в
  `TABS` визуальной QA + ширины **1024** и **1920**.
- **Изоляция сети:** все запросы кроме `127.0.0.1` abort'ятся.

## Метрики (на каждый шаг)

1. **html-overflow-x** — `scrollWidth ≤ clientWidth` (нет горизонтального скролла).
2. **html-overflow-y** — `scrollHeight ≤ clientHeight + 2`.
3. **offscreen** — элементы за пределами видимой области.
4. **overlaps** — пересекающиеся видимые button/input/select (false-positives исключены).
5. **tappable-targets** — кликабельные < 44px (информативная).
6. **card-actions one line** — действия в одну строку.
7. **console** — JS-ошибки (`pageerror` + `console.error`) — **падают** прогон.

## Результаты 3.9.0

```
checks 351 failed 0 shots 149
```

- **351 проверка, 0 не пройдено, 149 скриншотов** (9 × 2 × 8 + flows).
- 0 console errors, 0 offscreen, 0 overlaps, 0 card-actions failures.
- **Логи приложения чисты: 0 исключений** (в 3.8.0-style прогоне было 2 500 —
  устранено per-thread DB fix, `0c0eb44`).

## Коммит-ные артефакты (`docs/qa/3.9.0/screenshots/`, 29 файлов)

Выборка (по 9 ширинам sources / tab-posts / tab-accounts + dark на 390):
`320px-tab-posts.png`, `390px-tab-posts.png`, `390px-posts-dark.png`,
`1024px-tab-posts.png`, `1920px-tab-posts.png`, `390px-tab-accounts.png`, …
Полный прогон (все 149) — в `qa-artifacts/390-visual/` (внешний артефакт).

## Как воспроизвести

```bash
cd /c/Users/Andre/projects/mymp4
.venv/Scripts/python.exe tests/e2e/fixture_app.py --port 8200 --workdir .qa390 &
.venv/Scripts/python.exe tests/e2e/visual_qa.py --base http://127.0.0.1:8200 --out qa-artifacts/390-visual
```
Ожидаемо: `checks 351 failed 0 shots 149`.

## Ограничения

- **tappable-targets** — информативная (намеренно компактные iconbtn 32px).
- **overlaps** — эвристическая (центр-пересечение); редкие false-negatives
  компенсируются визуальным осмотром.
- **Десктоп** — mobile-first: на 1280/1440/1920 контент центрируется колонкой.
- **Анимации** — не проверяются (только финальные состояния).
