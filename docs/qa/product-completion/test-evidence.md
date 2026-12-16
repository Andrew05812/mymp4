# Test evidence — product completion (16–17.12.2026, ветка feat/product-completion)

Все прогоны — на локальном клоне `C:\Users\Andre\projects\mymp4`, ветка
`feat/product-completion`. Секретов в логах нет; env только тестовые
(`API_ID=1 API_HASH=0123… BOT_TOKEN=TEST:BOT OWNER_ID=1 TARGET_CHAT=-100…`).

## Backend (pytest)

| Прогон | Платформа | Результат |
|---|---|---|
| Полный `pytest tests/ --ignore=tests/e2e -q` (до correctness-pass) | Windows, py3.12, `.venv` | EXIT=0; 673 собрано (671 pass + 2 skip) |
| Полный `pytest tests/ --ignore=tests/e2e -q -rs` (после correctness-pass, HEAD `a9d965c`) | Windows, py3.12, `.venv` | EXIT=0; 695 собрано (693 pass + 2 skip). Skip-2 = `asyncio add_signal_handler is POSIX-only` (`test_startup_shutdown.py:244`, `test_telegram_resilience_20261212.py:180`) — платформенные, не новые |
| Полный `pytest tests/ --ignore=tests/e2e -q` (HEAD `a9d965c`) | Docker `mp4linux-base` (Linux, /opt/venv, requirements-dev доустановлен в контейнере) | EXIT=0, все точки зелёные (`qa-artifacts/`, DOCKER_EXIT=0) |
| Целевые: test_fr03_album_integrity (21), test_api_370 route-preview, test_capture, test_intake_errors, test_multiaccount_3130 | Windows | все зелёные |

Прямой summary-строки Windows-пайп не отдавал (известная особенность); критерий —
кода выхода 0. Коллекция пересчитана: 695 (673 + 21 FR-03 + 1 route-preview).

## Frontend (node --test)

- `tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` → **54 pass / 0 fail**
  (после correctness-pass: +1 route-plan pattern, +1 intake-label).
- Тесты этой ветки: журнал приёма (+1), честность bulk-forward (+1),
  rehydrate thumbs (+1), ссылки источника (+1), fwd-preview/results (+2),
  route-plan (+1).

## Browser E2E (Playwright Chromium, fixture-приложение)

`tests/e2e/e2e_3141_reliability.py --port 8099` на REAL fixture app + REAL UI:

| Прогон | Результат |
|---|---|
| run 1 (`qa-artifacts/pc_e2e_run1.json`) | ok=true, 41/41, EXIT=0 |
| run 2 (`qa-artifacts/pc_e2e_run2.json`) | ok=true, 41/41, EXIT=0 |
| после correctness-pass (`qa-artifacts/pc_e2e_3141_after.json`) | ok=true, 41/41, EXIT=0 (fixture changes не сломали регрессию) |

Матрица A–J (пароль-менеджмент, обрыв сети, медленная сеть, seek, обрыв медиа,
истёкший тикет, stall-watchdog, переключение вкладок, first-byte, остановка
медиа при закрытии) — без падений.

`tests/e2e/e2e_fr_completion.py --port 8097` — НОВЫЙ E2E correctness-pass
(15 реальных браузерных проверок FR-03/FR-06/FR-09):

| Прогон | Результат |
|---|---|
| run 1 (`qa-artifacts/pc_fr_e2e_run12.json`) | ok=true, 15/15, EXIT=0 |
| run 2 (`qa-artifacts/pc_fr_e2e_run2final.json`) | ok=true, 15/15, EXIT=0 |

- A (FR-03): аномальная группа 11 элементов — журнал приёма показывает «Аномальный
  альбом» с числом элементов; альбом в каталоге содержит ВСЕ 11 ячеек превью.
- B (FR-06): «Предполагаемое назначение» присутствует, честный вердикт от
  backend-движка, никогда не заявляет доставку, отдельный от истории блок.
- C (FR-09): 60 постов выбрано → предпросмотр показывает ВСЕ 60 (без cap 50);
  один пост с ошибкой загрузки остаётся видимым с «Повторить»; отправка
  заблокирована пока предпросмотр неполный; после ретрая — полный; отправлены
  РОВНО 60 просмотренных id; per-post панель «Итого: 60 ок».

## Lint

- `ruff check app/ app.py` — All checks passed (ruff 0.17.6). Критерий CI не
  нарушался; `tests/` под CI-критерий не входит и не трогался.

## Чего НЕ было

- Реальный Telegram (двухаккаунтный сценарий) — BLOCKED_OWNER.
- Реальный Android WebView — BLOCKED_OWNER.
- Prod-прогон новой ветки — ветка не развёрнута (нет разрешения владельца).