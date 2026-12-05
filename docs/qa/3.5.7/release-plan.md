# 3.5.7 — Release plan

## Цель
Безопасно выпустить в production исправление истории видео из 3.5.6
(`app/core/processor.py`), затем продолжить развитие жизненного цикла видео.

## Scope release (P1)
- **Единственное runtime-изменение**: `app/core/processor.py` (20 строк).
- Остальное между production и main — только тесты + документация (не runtime).
- **Без миграции схемы** (подтверждено diff'ом: нет `schema*`/`*.sql`).
- **Без frontend** (frontend не менялся → отдельный restart не нужен;
  `tg-video` — один процесс, один restart покрывает всё).

## Состав выпущенных коммитов (production `219c1ac` → main `e5a8e30`)
| commit | контент | runtime? |
|---|---|---|
| `31fd2a1` | 3.5.5: QA cross-interface + scale + P4 visual (E2E harness) | нет (tests/docs) |
| `e5a8e30` | 3.5.6: P4 single-emit + P2 real-schema test + docs | **да — `processor.py`** |

## Стратегия
1. Сверка состояния (local/origin/production, diff).
2. Повторная локальная проверка исправления (pytest + single-emit инварианты
   на production wiring).
3. WAL-aware backup production-БД + integrity_check.
4. Подготовка rollback (предыдущий commit + PID + backup; без restore БД, т.к.
   схема не меняется).
5. Deployment штатным механизмом (`docs/DEPLOYMENT.md` → "Updating").
6. Post-deploy проверка (commit, PID, healthz, telegram_connected, worker,
   очередь, логи, отсутствие restart loop).
