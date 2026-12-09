# mymp4 3.8.0 — Регрессионный отчёт

Полная регрессия на ветке `feat/3.8.0-comprehensive-upgrade` (до деплоя).
Все гейты зелёные.

## Сводка

| гейт | результат | примечание |
|---|---|---|
| **pytest (Windows)** | **319 / 319 зелёные** (318 pass + 1 POSIX-skip) | `app/` + `tests/` |
| **pytest (Linux/Ubuntu 24.04, Docker)** | **319 / 319 (EXIT=0)** | SIGTERM-тест здесь ПРОХОДИТ (не skip) |
| **ruff (`app/`)** | **clean** | весь `app/` |
| **frontend-тесты (node --test)** | **37 / 37 pass** | ui-logic + ui-ops (XSS, stall, ...) |
| **визуальная QA (браузер)** | **279 проверок / 0 сбоев / 113 скриншотов** | 9 ширин × 2 темы × 6 вкладок + flows |
| **реальный Telegram (набор 2)** | **107 доставок / 18 альбомов / 0 orphan** | beyond FakeClient |
| **linux_compat.sh (Ubuntu 24.04)** | **12 / 12 pass** | Telethon, app-entrypoint, SIGTERM, FFmpeg, unicode |

## Коммиты ветки (поверх `origin/main` = a99c5cc)

```
06dc8fc test(3.8.0): fix no-ffmpeg PATH strip to hide /usr/bin ffmpeg (Linux correctness)
eb4e9e3 chore(3.8.0): bump __version__ 2.0.0 -> 3.8.0
c296827 perf(3.8.0): batch post hydration (fix N+1 in history) + load/perf benchmarks
e55e0f8 feat(3.8.0) ux: overflow menu for source card (fix action-row wrap ≤375px), 9-width visual QA
184a76e feat(3.8.0): reliability — worker-stall signal + version the backup mechanism
bc44817 docs(3.8.0) + test: auth/security verification + frontend XSS regression test
5c01e95 docs(3.8.0): real Telegram integration QA (closes the fixture-only gap)
269c0ab docs(3.7.6): reconcile 3.7.6 docs with actual current state (3.8.0 cycle)
```

## Наблюдения, ставшие дефектами (найдены + исправлены в 3.8.0)

1. **Карточка источника: действия переносились на 2-ю строку (≤375px)** — «Посты»
   осиревала. Исправлено: overflow-меню ⋯ (аккаунт + копировать ID) + компактная
   строка (5 основных контролов от 320px). `e55e0f8`.
2. **N+1 в истории постов** (`list_for_source`: 101 запрос на страницу 100).
   Исправлено: batched hydration (1 IN-запрос). `c296827`.
3. **Нет сигнала о зависшем воркере** — добавлен `stale_inflight()` + `worker` в
   `/api/monitoring` + баннер в UI. `184a76e`.
4. **`__version__` было 2.0.0** (устарело) — обновлено до 3.8.0. `eb4e9e3`.
5. **Тест «no ffmpeg» невалиден на Linux** (PATH-strip не скрывал /usr/bin) —
   исправлен helper. `06dc8fc`.

## Что НЕ тронуто (согласно ограничению «сохранить всё работающее»)

- Аутентификация (схема 3 слоёв, owner-всегда, allow-list) — без изменений.
- SQLite (двигатель, single-conn + RLock + WAL) — без изменений.
- Storage (orphan-only, restore-safety keep=5) — перепроверен, без изменений.
- Delivery/processing pipeline — без изменений (усилен сигнал мониторинга).

## Среда регрессии

- **Windows (dev)**: `C:\Users\Andre\projects\mymp4`, venv, Playwright+Chromium,
  Docker Desktop+WSL2, ffmpeg (WinGet).
- **Linux/Ubuntu 24.04**: `mp4linux-base:latest` (Docker, app-зависимости в
  `/opt/venv`; для pytest дополнительно ставятся `pytest httpx anyio`).
- **Реальный Telegram**: отдельный тестовый TG-аккаунт + тестовые каналы (не
  прод), Flowseal MTProxy `127.0.0.1:1443` (общая инфраструктура, не менялась).

## Вывод

Ветка `feat/3.8.0-comprehensive-upgrade` **готова к выпуску**: вся регрессия
зелёная на двух ОС, ruff clean, браузер + реальный Telegram пройдены. 5 реальных
наблюдений превращены в исправления (все с регрессионными тестами).
