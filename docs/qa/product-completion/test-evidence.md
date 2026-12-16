# Test evidence — product completion (20.12.2026, ветка feat/product-completion)

Все прогоны — на локальном клоне `C:\Users\Andre\projects\mymp4`, ветка
`feat/product-completion`. Секретов в логах нет; env только тестовые
(`API_ID=1 API_HASH=0123… BOT_TOKEN=TEST:BOT OWNER_ID=1 TARGET_CHAT=-100…`).

## Backend (pytest)

| Прогон | Платформа | Результат |
|---|---|---|
| Полный `pytest tests/ --ignore=tests/e2e -q` | Windows, py3.12, `.venv` | EXIT=0; 673 собрано (671 pass + 2 skip). Прямой summary-строки Windows-пайп не отдавал (известная особенность); критерий — кода выхода 0 |
| Полный `pytest tests/ --ignore=tests/e2e -q` | Docker `mp4linux-base` (Linux, /opt/venv) | EXIT=0, все точки зелёные |
| Целевые: test_api, test_db, test_caption_preview, test_intake_errors, test_verify_and_retry | Windows | все зелёные |

Skip-2 — существующие платформенные пропуски (не новые); точные причины в
`-rs` не зафиксированы в тихих логах — NOT_TESTED в части формулировки причины.

## Frontend (node --test)

- `tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` → **52 pass / 0 fail**.
- Новые тесты этой ветки: журнал приёма (+1), честность bulk-forward (+1),
  rehydrate thumbs (+1), ссылки источника (+1), fwd-preview/results (+2).

## Browser E2E (Playwright Chromium, fixture-приложение)

`tests/e2e/e2e_3141_reliability.py --port 8099` на REAL fixture app + REAL UI:

| Прогон | Результат |
|---|---|
| run 1 (`qa-artifacts/pc_e2e_run1.json`) | ok=true, 41/41, EXIT=0 |
| run 2 (`qa-artifacts/pc_e2e_run2.json`) | ok=true, 41/41, EXIT=0 |

Матрица A–J (пароль-менеджмент, обрыв сети, медленная сеть, seek, обрыв медиа,
истёкший тикет, stall-watchdog, переключение вкладок, first-byte, остановка
медиа при закрытии) — без падений.

## Lint

- `ruff check app/ app.py` — All checks passed (ruff 0.17.6). Критерий CI не
  нарушался; `tests/` под CI-критерий не входит и не трогался.

## Чего НЕ было

- Реальный Telegram (двухаккаунтный сценарий) — BLOCKED_OWNER.
- Реальный Android WebView — BLOCKED_OWNER.
- Prod-прогон новой ветки — ветка не развёрнута (нет разрешения владельца).