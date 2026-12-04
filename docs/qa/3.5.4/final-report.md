# 3.5.4 · Финальный отчёт (mymp4)

**Дата:** 2026-12-04 · **Ветка:** main · **Production:** GMKtec K12 (mysw)

## 1. Что сделано по приоритетам

| Приоритет | Результат |
|---|---|
| **P1** Mini App UX | Исправлено 3 визуальных дефекта (queue 3×3 grid → 4 чипа-суммара; 6 stat-карточек → адаптивная сетка; backup — pill целостности). Интерактив 11/11. |
| **P2** Загрузка | ~22 с **не воспроизводится** (локаль 0.24 с, публичный 1–1.6 с). Причина — cold wake Tailscale-туннеля, не приложение. `no-cache` оставлен (намеренно). Оптимизация приложения не потребовалась. |
| **P3** B-8 источники | Бот ↔ Mini App **согласованы** (общая SQLite, одна SQL, одна семантика истечения, оба пишут audit, бот — readback). Cross-interface 10/10. Функциональных дефектов нет. |
| **P4** Polling | (в mysw_bot) честная наблюдаемость: state-transition логи, rate-limit 5 мин, рестарт верифицируется `get_me`, честный heartbeat, нет churn. 16/16 + 97/97. |

## 2. Изменённые файлы (production-код)

- `static/ui-ops.js` (+47) — `tgvQueueSummary()`, backup integrity pill.
- `index.html` (+8) — адаптивная `.statgrid`, CSS `.qsummary/.qchip`.
- (backend `app/` — **0 изменений** в деплое)

Остальное: `tests/e2e/*` (shot/interactive/perf/source_sync), `scripts/qa.*`, `docs/qa/3.5.4/*`, `.gitignore`.

## 3. Production деплой

| Шаг | Результат |
|---|---|
| Версия до | `7887d9c` (3.5.2) |
| Версия после | **`0891078`** (3.5.4) — fast-forward `git pull`, 0 конфликтов |
| Деплой привносит (app-код) | **только frontend** (`index.html`, `static/ui-ops.js`) |
| `systemctl restart tg-video.service` | выполнен (MCP service_ctl), MainPID 607191, старт 06:30 MSK |
| healthz | `{"status":"ok","telegram_connected":true}` ✅ |
| Telegram-соединение | **true** ✅ |
| Новый frontend в served | `.qsummary` (index.html) + `tgvQueueSummary` (ui-ops.js) ✅ |
| Журнал (err) после рестарта | чистый (нет записей) ✅ |
| Публичный URL | отдаёт 3.5.4 (`.qsummary`), TTFB 1126 мс ✅ |

**Откат** (не потребовался): `git checkout 7887d9c && service_ctl restart`.

## 4. GitHub

- **Commits:** `9ad0622` (P1 UX), `0891078` (QA-инфра + доки).
- **Ссылки:** `github.com/Andrew05812/mymp4/commit/9ad0622`, `.../commit/0891078`.
- **Push:** `git ls-remote origin main` → `0891078…` = local main ✅ (подтверждено).
- Секретов в коммитах нет (проверено сканом staged-diff).

## 5. Результаты тестов (локально, Windows)

| Набор | Команда | Результат |
|---|---|---|
| Frontend unit | `node tests/ui-ops.test.mjs` | **16/16** |
| Backend | `python -m pytest -q` | **130/130** |
| Интерактив (Chromium, fixture) | `tests/e2e/interactive_354.py` | **11/11** (0 console err, 0 failed req, 0 5xx) |
| Source-sync (P3) | `tests/e2e/source_sync_354.py` | **10/10** |
| Performance (P2) | `tests/e2e/perf_354.py` | локаль 0.24 с / публичный 1–1.6 с |

0 regressions.

## 6. Разделение окружений (что где проверено)

- **Windows (Chromium/Playwright)**: весь UI-аудит (6 табов × 5 вьюпортов × 2 темы),
  интерактивные сценарии, source-sync, локальный perf — против **настоящего** приложения
  (fixture `:8091`). Это **не** production и **не** реальный Telegram-клиент.
- **Публичный (реальный)**: 4 прогона реального публичного URL (read-only) + проверка
  после деплоя (3.5.4 frontend live).
- **Production (mysw)**: healthz + telegram_connected + served-фронт + журнал + публичный
  URL. Проверено **вживую**.
- **Реальный Telegram-клиент / эмулятор**: frontend-изменения не требуют реального
  Telegram (WebApp-логика верифицирована в Chromium-эмуляции). Реальный клиент **не**
  использовался — для UI-изменений это корректно.

## 7. Известные ограничения

- P4 (polling) проверен **в isolation** (fake tg/updater), **не** на живом Telegram —
  в production сработает при следующем реальном сбое (см. mysw_bot/polling-observability.md).
- Причина ~22 с атрибутирована как **наиболее вероятная** (cold Tailscale wake), но
  per-hop timing через публичный адрес недоступен — точное значение 22 с подтвердить
  instrument-методами не удалось. Приложение как источник **исключено** замерами.
- `mysw_bot` (P4) **не** задеплоен в production (Docker rebuild + прерывание живого
  polling) — закоммичен и опубликован (`f929c71`), готов к выкатке в удобное время.

## 8. Оставшиеся задачи / следующие итерации

- (опц.) При жалобах на ~22 с: измерить wake-время Tailscale на GMKtec в момент сбоя;
  при подтверждении — keepalive туннеля / отключить low-power.
- (опц.) Деплой mysw_bot `f929c71` (P4 observability) в удобное время.
- (опц.) Vite bundle / long max-age — только при подтверждённой рецессии P2.

## 9. Общий вывод

Iteration 3.5.4 **завершена и задеплоена** (mymp4 frontend). Все 4 приоритета закрыты
результатами с верификацией: P1 (UI исправлено, 11/11), P2 (задержка не приложения,
оптимизация не нужна), P3 (источники согласованы, 10/10), P4 (наблюдаемость, 97/97).
Production healthy, telegram_connected true, новый frontend live публично.
