# 3.5.8 — Выпуск D-357-1 (P1)

## Что выпускается
D-357-1 (из 3.5.7): `video.enqueued` — **одно событие на переход** create/reclaim.
Runtime-изменения: `app/core/queue.py` + `app.py`. **Без миграции схемы** (подтверждено diff).

## Повторная проверка перед deploy
- mymp4 local == origin/main == `a0dd060`; production был `e5a8e30`.
- Diff production→main (runtime) = **только** `app.py` + `app/core/queue.py` (D-357-1)
  + `.gitignore` + тесты + docs. **Нет schema/migration**.
- **pytest: 136 passed** (локально и в production).
- D-357-1 инварианты (production wiring, scratch isolated DB):
  - create → **1** `video.enqueued`
  - live re-encode (dedup) → **0** новых (no-op, dedup не нарушен)
  - dead_letter → 1 dead, **0** `video.delivery_failed`
  - reclaim → **+1** `video.enqueued` (ровно одно новое на переход)
- Production wiring: **один общий `event_log`** (app.py:60) передан в `Queue`,
  `VideoProcessor`, monitor — события не теряются из Истории.
- `source_title` передаётся хендлером в `enqueue` корректно.

## Ruff
- 2 предсуществующих косметических предупреждения в `app.py` (I001 import sort,
  F401 unused `time`) — **НЕ** введены D-357-1, не ломают runtime (pytest/compileall OK).
  В этом релизе не исправляю (держу выпуск минимальным); фиксирую как отдельный
  не-блокирующий пункт.
