# mymp4 3.9.0 — Performance & Concurrency (§8)

## Конкурентность: реальная N-parallel + worker-stall

### Defect, исправленный: конкурентные 500 (per-thread DB)
- **Было:** одна общая sqlite3-conn (`check_same_thread=False`) без сериализации
  → под конкурентной нагрузкой (API threadpool + worker + event-loop) порча
  курсоров + утечка implicit-транзакции → **500**:
  - `TypeError: 'NoneType' object is not subscriptable` (fetchone() на COUNT);
  - `sqlite3.InterfaceError: bad parameter or other API misuse`.
- **Воспроизведено** детерминированно: 300 конкурентных `GET /api/accounts` →
  **много 500**. После фикса — **0/300**.
- **Исправлено:** `ThreadLocalConnection` (per-thread conn к одному WAL-файлу).
  `app/core/db.py` + `app.py:84`. Регрессионный тест:
  `tests/test_concurrency_db.py` (200 конкурентных запросов → 0 5xx).

### N-parallel worker (реальный сценарий)
`tests/test_queue.py` (§8):
- **claim уважает limit** и **lease**: `claim(limit=K)` никогда > K; в-полёте
  (leased) задача **не пере-клаймится** следующей итерацией/воркером → нет
  double-delivery.
- **Истинная N-way конкурентность:** паттерн воркера (`asyncio.gather` над
  заявленным батчем) даёт **N-way** параллелизм (max concurrency == N; N sleepers
  завершаются ~за одно sleep-окно, а не N сериальных).
- **Worker-stall:** в-полёте задача с истёкшим lease → `stale_inflight()`
  (processing и sending); завершение снимает сигнал → мониторинг **не**
  «ложно-здоров».

## Производительность: count уважает q + фильтры

- **Было (3.8.0):** `GET /api/posts` **count** не учитывал текстовый `q`.
- **Стало (FR-09, `d1d6c9f`):** общий конструктор WHERE `_where_posts()` строит
  и список, и `count` → **count == len** при любых `q`/kind/source. Проверено
  `e2e_390` (12/12: global list, count==len, source partition, q, kind).
- Ограничение N+1 в истории (3.8.0, batched hydration 101→2 запроса) **сохранено**
  и не регрессирует.

## Итоговые метрики

| гейт | результат |
|---|---|
| pytest (Windows) | **345 passed + 1 skipped** (POSIX SIGTERM-skip) |
| pytest (Linux/Ubuntu 24.04, Docker) | **346 passed** (SIGTERM-тест проходит) |
| ruff `app/` | clean |
| frontend `node --test` | **19/19** |
| in-process E2E | `e2e_390` 12/12, `e2e_391` 23/23, `e2e_392` 15/15 |
| visual QA | 351 / 0 / 149 |
| linux_compat | 12/12 |
| конкурентность | 300 → **0** 500; visual QA log **0** исключений |

> Полная нагрузка/p50/p95 на проде **не проводилась** (прод — не тестовая
> машина); бенчмарки производительности из 3.8.0 (умеренный датасет, все
> key-эндпоинты < 28 ms p99) сохраняются как референс. В 3.9.0 акцент —
> **конкурентность** и **count==filter**, не raw-скорость.
