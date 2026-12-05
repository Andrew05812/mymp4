# 3.5.7 — Жизненный цикл видео (P2)

Полный трассинг пути видео по фактическому production-коду.

## Путь (production)
1. **Источник** — `sources` (channel_id, category_id); активен, не на паузе.
2. **Детект** — `app.py on_new_message` (`@client.on(events.NewMessage)`):
   пропускает outgoing/private, отсутствующий route, источник на паузе,
   не-видео (`forward.is_video_message`), уже отправленное (`db.is_sent`).
3. **Задача** — `work_queue.enqueue(chat_id, msg_id, grouped_id, ...)`:
   - idempotency по `(source_id, tg_msg_id)`;
   - **единственный источник события `video.enqueued`** (create и reclaim) —
     **исправлено в 3.5.7** (D-357-1);
   - live-задача → no-op (без события);
   - терминальный сбой → reclaim (reset в pending) + одно событие.
4. **Очередь** — `queue` (WAL, leases, `next_attempt_at`, backoff).
5. **Worker** — `queue_worker` (parallel=2): `claim` → `processor.process`.
6. **Правила** — `resolver.evaluate_message` (min/max длительность, размер,
   ключевые слова, альбомы) → `video.filtered` / `video.duplicate`.
7. **Destination** — `category_topic(category_id)`; нет → `queue.fail(permanent)`
   → **один** `video.dead_letter` (P4).
8. **Доставка** — `sink.send_file` (single) / `sink.send_album` (альбом);
   `queue.start_delivery` → `sending`.
9. **Результат**:
   - успех → `queue.complete` + `video.delivered`;
   - FloodWait/временный → `queue.fail` → **один** `video.retry` (P4);
   - необратимый → `queue.fail(permanent)` → **один** `video.dead_letter` (P4).
10. **История** — `events` → Mini App «История» (label + человек-описание +
    «Технические детали» с etype) и бот «История».

## Согласованность состояний
- Единственный эмитер доставки-событий: `queue.fail` / `queue.complete` (P4) +
  `queue.enqueue` (enqueued, 3.5.7). Processor не дублирует.
- Статусы очереди ↔ события: `retry_wait`↔`video.retry`,
  `dead_letter`↔`video.dead_letter`, `succeeded`↔`video.delivered`,
  `delivery_unknown`↔`video.retry`(status=delivery_unknown), `cancelled`↔`video.cancelled`.

## Проверенные участки
- **Детект/дедуп**: idempotency + `sent` ledger → нет дублей; повторная
  обработка сообщения не создаёт новую live-задачу.
- **Retry/backoff/dead_letter**: `max_attempts=3`, экспоненциальный backoff,
  permanent-ошибки не зацикливаются (сразу dead_letter).
- **delivery_unknown / verify_and_retry**: после рестарта `sending`→
  `delivery_unknown` (**не** слепой повтор); повтор — только явным
  «Отправить ещё раз» (`/api/queue/{id}/verify-retry`). Опасной повторной
  отправки нет.
- **Восстановление**: `recover()` — processing→pending, sending→unknown,
  retry_wait по сроку→pending.

## Найденные проблемы
- **D-357-1 (исправлено)** — двойное `video.enqueued` при reclaim.
- **D-357-2 (задокументировано, Low)** — частичная ошибка `send_album` →
  fallback `_send_single(anchor)` может отправить anchor повторно (дубль).
  Не менял доставку: нет воспроизводимого теста (реальный Telegram недоступен),
  и по заданию delivery-логика не меняется без обоснования. Усиление описано
  в `defects.md`.
- **Легаси**: `forward.forward_video_event` — мёртвый код (production использует
  очередь/processor; из `forward` в проде только чистые хелперы
  `is_video_message`/`passes_min_duration`). Не удалял (вне scope, не дефект).
