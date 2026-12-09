# mymp4 3.9.0 — Queue & History (FR-02)

Статус: **VERIFIED-LOCAL** (код + unit `tests/test_queue.py` + E2E `e2e_391`).

## 3-стороннее различение (ключевое для FR-02)

- **Queue item** (`queue` table, `task_id`) — единица работы pipeline: «надо
  обработать/доставить сообщение X из источника Y». Живёт своей life-cycle
  (pending → processing → sending → succeeded / retry_wait / dead_letter /
  delivery_unknown / cancelled).
- **mymp4 post** (`posts`/`post_items`) — сохранённый контент (пост/альбом),
  который пользователь видит в «Постах» и может forward-ить.
- **Оригинальный TG-сообщение** (`source_id` + `origin_msg_id`) — источник в
  Telegram, на который ведёт честная ссылка (FR-01).

Одна и та же «вещь» на трёх уровнях; удаление/повтор на уровне queue **не трогает**
историю post (они разные таблицы) и не удаляет оригинал в Telegram.

## Действия над очередью

| действие | эндпоинт (`ops.py`) | поведение |
|---|---|---|
| пауза / resume всей очереди | `/api/queue/pause`, `/api/queue/resume` | глобальный стоп/старт |
| retry (один / пакет) | `/api/queue/{id}/retry`, `/api/queue/retry` | вернуть в обработку |
| cancel | `/api/queue/{id}/cancel` | отменить **ожидание**; за задачу в полёте — нет (см. ниже) |
| verify-retry | `/api/queue/{id}/verify-retry` | `delivery_unknown` → повтор с проверкой |
| delete (один / пакет) | `/api/queue/{id}/delete`, `/api/queue/delete` | удалить запись queue |

**Безопасный cancel:** задача в статусе `sending` (в полёте доставки) **отказывается**
к cancel (409/404) — нельзя «отменить» то, что уже ушло/уходит; cancel доступен
для ожидающих (`pending`/`retry_wait`). Это подтверждено в `e2e_391`:
cancel pending → 200; cancel `sending` → **отказ** (как и задумано).

**Повтор:** `dead_letter` → retry → 200; bulk retry (по списку id) → 200 + `retried>=0`.

## Идempotency / защита от повторной обработки

Дедупликация сообщений — по `(source_id, origin_msg_id)` + `sent`-таблица
downstream; повторное событие не создаёт второй post / вторую доставку.

## Верификация

- **E2E:** `tests/e2e/e2e_391_fr_verification.py` (23/23) — список/counts,
  cancel pending OK, cancel `sending` отказ, retry dead_letter, bulk retry.
- **Unit:** `tests/test_queue.py` (среди прочего: жизненный цикл, retry,
  dead-letter, delivery_unknown → verify-retry → pending; плюс §8: N-parallel
  claim + lease + stale-inflight).
