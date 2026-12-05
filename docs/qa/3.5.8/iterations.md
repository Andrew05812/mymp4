# 3.5.8 — Итерации (цикл проверки)

Цикл: пользователь → проблема → разработчик → исправление → повторная проверка.

## Итерация 1 — P1: сверка + повторная проверка D-357-1
1. mymp4 local==origin==`a0dd060`; production `e5a8e30`. Diff runtime = только
   `app.py`+`queue.py` (D-357-1), **без миграции**.
2. pytest **136**; scratch single-emit (production wiring): create=1 / live no-op
   / dead=1 / reclaim=+1, 0 failed. Общий `event_log` подтверждён.
3. WAL-aware backup (integrity ok, schema v6, 516 задач).

## Итерация 2 — P1: deployment D-357-1
1. Штатный deploy (`docs/DEPLOYMENT.md`): pull → compileall → pytest 136 → restart.
2. Post: active, PID `811318`, 0 restarts, healthz ok, worker active, очередь
   516 сохранена, без ошибок. **Выпущено.**

## Итерация 3 — P2: анализ реального контракта Telethon
1. Прочитал `TelegramClient._send_album` (Telethon 1.46): один атомарный
   `SendMultiMediaRequest` → частичной доставки элементов нет.
2. Выяснил, что дубль возможен при **неопределённом** результате (timeout/crash).

## Итерация 4 — P2: воспроизводимость (Fake Sink) + подтверждение дефекта
1. `tests/fake_sink.py` + `tests/album_matrix.py` (server-side truth).
2. До фикса: unknown_result / crash / (неатомарный) partial → **anchor 2x = DUP**.
3. D-357-2 **подтверждён** (путь: неопределённый результат → слепой fallback).

## Итерация 5 — P2: исправление + регрессия
1. `except` в `_send_album` → `delivery_unknown` (FloodWait → retry), без
   слепого resend anchor.
2. 7 регресс-тестов; матрица: DUP → ok; pytest **143**; node **19**.
3. Одиночное видео не сломано (регресс-тесты).

## Итерация 6 — P3/P4: UX + визуал
1. Нашёл: история показывала delivery_unknown как «авто-повтор» (вводит в
   заблуждение). Визуальный QA (Chromium) это **поймал**.
2. Точечный фикс label/hint (status-aware); `tgvHistoryRow` передаёт status.
3. E2E 12/12; скриншоты History/Queue (390/768).
4. Финальная регрессия: pytest 143, node 19, E2E 12/12.

## Итог
6 итераций. Все существенные проверки с регрессией; production не был тестовой
средой; дубль элементов альбомов исключён.
