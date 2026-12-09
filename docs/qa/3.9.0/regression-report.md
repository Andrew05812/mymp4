# mymp4 3.9.0 — Regression Report (полная)

## Полный набор тестов

| набор | инструмент | результат |
|---|---|---|
| Pytest (Windows) | `.venv/Scripts/python.exe -m pytest -q -p no:warnings` | **345 passed, 1 skipped** (POSIX SIGTERM) |
| Pytest (Linux/Ubuntu 24.04) | Docker `mp4linux-base:latest` | **346 passed** (SIGTERM-тест проходит) |
| Frontend | `node --test tests/frontend/` | **19/19** |
| ruff `app/` | `ruff check app/` | **clean** |
| linux_compat | `bash deploy/qa/linux_compat.sh` | **12/12** |
| E2E global posts (FR-09) | `tests/e2e/e2e_390_global_posts.py` | **12/12** |
| E2E FR verification (FR-02/04/05/06/07/08/11) | `tests/e2e/e2e_391_fr_verification.py` | **23/23** |
| E2E navigation (FR-01) | `tests/e2e/e2e_392_navigation.py` | **15/15** |
| Визуальная QA | `tests/e2e/visual_qa.py` | **351 / 0 / 149** |

> 1 skipped (Windows) — POSIX SIGTERM-тест (`tests/test_queue.py::test_sigterm…`)
> — ожидаемо (Windows не поддерживает `loop.add_signal_handler`). На Linux он
> **проходит** (346 = 345 + 1).

## Дефекты → fixes (все с регрессионными тестами)

| дефект | фикс | commit | тест |
|---|---|---|---|
| FR-11 `is_primary` не ставился (id=1) | `_ensure_primary()` авторитетен | `0890813` | `tests/test_accounts.py` (2) |
| FR-10 приоритет `state_of()` инвертирован | owner > revoked > blocked > allowed | `aa24c33` | `tests/test_password_auth.py` |
| §8 конкурентные 500 (общая conn) | `ThreadLocalConnection` per-thread | `0c0eb44` | `tests/test_concurrency_db.py` |

## Наработка без регрессий

- Движок БД (SQLite/WAL) — тот же; `ThreadLocalConnection` — обёртка, не смена.
- Storage (orphan-only, restore-safety keep=5) — без изменений.
- Delivery pipeline — без изменений (усилена надёжность DB).
- Аутентификация — расширена (open-access), не ослаблена (lockout/revocation/
  owner сохранены).
- Коммит-ный `__version__ = "3.9.0"`; деплой-метка `3.9.0` (`app/__init__.py`);
  **схема v9 без изменения**.

## Конкурентность (отдельно)

- 300 конкурентных `GET /api/accounts`: **было** много 500 → **стало 0/300**
  (`tests/test_concurrency_db.py`).
- Визуальная QA: **0** исключений в логе (было 2).

## Кросс-ОС (Windows + Linux/Ubuntu 24.04)

- **Windows (dev, MSYS/MinGW):** 345 + 1 skipped (SIGTERM).
- **Linux/Ubuntu 24.04 (Docker `mp4linux-base`):** 346 passed, 0 fail.
  SIGTERM-тест проходит (POSIX). Ruff + linux_compat 12/12.

## Вывод

Полная локальная регрессия **зелёная** на двух ОС; все 3 дефекта 3.9.0 закрыты
с регрессионными тестами; 0 5xx под конкурентной нагрузкой.
