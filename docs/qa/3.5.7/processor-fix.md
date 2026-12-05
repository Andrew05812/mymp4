# 3.5.7 — Проверка исправления processor.py (P1)

## Фикс (из 3.5.6, `e5a8e30`)
`app/core/processor.py`: удалены 3 избыточных `self._emit(...)` в ветках сбоя
доставки. Единственный эмитер переходов состояния — `queue.fail()`:
- временный сбой / FloodWait → **один** `video.retry`;
- необратимый (message not found / no destination) → **один** `video.dead_letter`.
Раньше поверх `queue.fail` дополнительно эмитился `video.delivery_failed`, из-за
чего временная ошибка выглядела как окончательный провал.

## Критическая проверка wiring (§5)
Подтверждено, что **Queue и Processor разделяют ОДИН экземпляр EventLog** в
production (`app.py`):
```python
event_log = EventLog(db_conn)                 # единый
work_queue = Queue(db_conn, eventlog=event_log, ...)
_tg_processor = VideoProcessor(events=event_log, ...)
```
→ эмит `queue.fail` и эмит `processor` пишут в **одну** БД через **один**
EventLog — событие не дублируется и не теряется.

## Повторная локальная проверка (Windows, до deployment)
- **pytest**: **133 passed** (свежий запуск).
- **Regресс-тесты processor**: 8/8 (включая 3 P4: single dead_letter, single
  retry, retry без failed).
- **Single-emit инварианты на production wiring** (реальный `Database` +
  `EventLog` + `Queue`, scratch БД):

| Сценарий | Статус | retry | dead_letter | delivery_failed |
|---|---|---|---|---|
| Временная ошибка (FloodWait) | `retry_wait` | **1** | 0 | **0** |
| Сообщение не найдено (permanent) | `dead_letter` | — | **+1** | **0** |
| Нет destination (permanent) | `dead_letter` | — | **+1** | **0** |

Каждый переход = **ровно одно** событие; `video.delivery_failed` = 0 (процессор
его больше не эмитит).

## После deployment (production)
- `grep -c "VIDEO_DELIVERY_FAILED\|VIDEO_RETRY" app/core/processor.py` → **0**.
- Сервис healthy, worker активен, очередь сохранена (см. production-deployment.md).
- Повторную генерацию ошибок на production **не** выполнял (только read-only
  проверка версий/состояния); бизнес-логику проверил на локальной scratch-БД.

## Вывод
Исправление корректно, wiring подтверждён, единственность события доказана на
реальной логике. Выпущено в production.
