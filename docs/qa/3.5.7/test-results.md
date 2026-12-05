# 3.5.7 — Результаты тестов

## Автоматизированные (Windows, локально)

| Сбор | Команда | Результат |
|---|---|---|
| Python (полный) | `.venv/bin/python -m pytest` | **136 passed** (было 133; +3 регресс-теста D-357-1) |
| Queue (D-357-1) | `pytest tests/test_queue.py` | **16 passed** |
| E2E UI (Chromium v1124, fixture :8092) | `tests/e2e/e2e_357.py` | **4/4 PASS** |
| P1 single-emit (production wiring, scratch) | живой прогон | ✅ (см. processor-fix.md) |

> Frontend (Node) тесты: в этой итерации frontend **не менялся**; изменения
> только в backend (`queue.py`, `app.py`). Отдельный frontend-прогон не
> требовался.

## E2E 357 — шаги (4/4)
1. ✅ DB single-emit: ровно одно `video.retry` для временного сбоя
2. ✅ DB single-emit: ровно одно `video.dead_letter` для потерянного видео
3. ✅ DB single-emit: **ноль** `video.delivery_failed` (фикс P4)
4. ✅ UI: История рендерит строки наших событий

## D-357-1 регресс-тесты (tests/test_queue.py)
- `test_enqueue_emits_single_event_on_create` — 1 событие на create
- `test_reenqueue_after_dead_letter_emits_single_event` — reclaim = ровно +1
  (detail="reclaimed")
- `test_live_task_reenqueue_is_noop_no_event` — live re-enqueue без события

## Честная классификация уровней проверки
- **Локальный pytest (Windows)** — реальный код + реальный SQLite. ✅
- **E2E UI (Chromium, /qa)** — реальный рендер Mini App (CSS/JS). ✅
- **Production healthchecks** — реальные (см. production-deployment.md). ✅
- **Настоящий Telegram-клиент / живая доставка** — **нет** (автономный прогон;
  production не использовался как тестовая среда, тестовые ошибки не создавал).
