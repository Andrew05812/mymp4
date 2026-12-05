# 3.5.8 — Исправление доставки альбомов (D-357-2)

## Перепричина
`processor._send_album` при любом исключении делал безусловный
`except: _send_single(anchor)`. `_send_single` повторно отправлял anchor, не
проверяя, доставлен ли он. При **неопределённом** результате (timeout/crash
после фиксации Telegram) это давало **дубль anchor**.

## Решение
Вместо слепого fallback на «anchor как single», при ошибке отправки альбома
задачу переводим в честное `delivery_unknown`:

```python
except FloodWaitError as exc:
    # запрос отклонён ДО доставки (retry безопасен)
    queue.fail(tid, error=f"FloodWait {exc.seconds}"); return "retry_wait"
except Exception as exc:
    # результат не подтверждён — НЕ повторять вслепую
    queue.mark_unknown(tid, reason=f"album send unconfirmed: {str(exc)[:180]}")
    return "delivery_unknown"
```

- **FloodWait** → `retry_wait` (запрос не доставлен, retry безопасен) — как для
  одиночного видео.
- **Любое другое исключение** (timeout/crash/unknown) → `delivery_unknown`
  (`queue.mark_unknown` — существующий безопасный механизм).
- `claim()` **не** авто-реклаймрует `delivery_unknown`; повтор только явным
  `verify_and_retry` («Отправить ещё раз») после ручного подтверждения.
- **Безусловного повторного send anchor нет** → дубль исключён.
- **without** migration of the DB (no schema change). `mark_sent` при ошибке
  не вызывается (ничего не помечается как доставленное без подтверждения).

## Почему так (а не other options)
- Реальный `SendMultiMediaRequest` атомарен: «частичный успех по элементам»
  невозможна, поэтому нет смысла вести per-item учёт доставки — достаточно
  честного «результат не подтверждён».
- `delivery_unknown` + `verify_and_retry` — уже существующая, проверенная в
  3.5.6 безопасная модель (её же использует `recover()` для stuck-`sending`).
- Не заявляем exactly-once: Telegram API не даёт такой гарантии; при неясном
  результате система **честно** показывает неопределённость.

## Компоненты
- `app/core/processor.py` — `_send_album` (fallback → delivery_unknown).
- `static/ui-ops.js` — история различает `video.retry`+`delivery_unknown`
  («Доставка не подтверждена» + ручной подсказка) от авто-retry.
- `tests/test_processor.py` — 7 регресс-тестов (альбомы + одиночные).
- `tests/fake_sink.py`, `tests/album_matrix.py` — воспроизводимая модель.
