# 3.5.7 — Итерации (журнал циклов проверки)

Цикл «пользователь → проблема → разработчик → исправление → повторная проверка».

## Итерация 1 — P1 Release (исправление processor.py из 3.5.6)
1. Сверка: local == origin == `e5a8e30`; production `219c1ac`; diff = только
   `processor.py` (runtime), без миграции.
2. Локальная проверка: pytest 133; single-emit инварианты на production wiring
   (1 retry / 1 dead_letter / 0 failed).
3. WAL-aware backup + integrity ok + rollback plan.
4. Deployment штатным механизмом (git pull → compileall → pytest 133 → restart).
5. Post-check: commit `e5a8e30`, active, healthz ok, worker active, очередь 514
   сохранена, 0 restarts, нет ошибок. **Итог: выпущено, healthy.**

## Итерация 2 — P2 lifecycle research
1. Трассинг полного пути (forward→queue→processor→events→UI).
2. Обнаружено: **D-357-1** (двойное `video.enqueued` при reclaim) —
   воспроизведено на scratch (create=1, reclaim=+2).
3. Обнаружено: D-357-2 (album partial-failure) — задокументировано Low,
   не меняю delivery без воспроизводимого теста.
4. Проверены delivery_unknown/verify_and_retry, retry/dead_letter, дедуп,
   destination — корректны.

## Итерация 3 — P2 fix (D-357-1)
1. **Исправление**: `queue.enqueue` — единственный эмитер `video.enqueued`
   (create+reclaim, +`source_title`); хендлер не дублирует.
2. Регресс-тесты (3) в `tests/test_queue.py`.
3. Запуск: pytest **136**; живой scratch: reclaim = +1 (было +2). ✅
4. E2E 357: 4/4 (DB single-emit + UI). ✅
5. Связанные сценарии (live re-enqueue no-op, create single) — покрыты тестами.

## Итог
3 итерации. Все существенные проверки выполнены с регрессией; production не
использовался для экспериментов.
