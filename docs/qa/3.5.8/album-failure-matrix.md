# 3.5.8 — Матрица сценариев Fake Telethon Sink

Полный прогон **реального** `VideoProcessor` на управляемом sink (scratch-БД,
без production, без реального Telegram). Детали: `album-matrix.json` (до) и
`album-matrix-after.json` (после фикса).

## До фикса (blind fallback → anchor resend)
| Сценарий | result | status | anchor | any_dup |
|---|---|---|---|---|
| full_success | succeeded | succeeded | 1x | ok |
| error_before | retry_wait | retry_wait | 0x | ok |
| partial_success | succeeded | succeeded | **2x** | **DUP** |
| unknown_result | succeeded | succeeded | **2x** | **DUP** |
| crash_after_send | succeeded | succeeded | **2x** | **DUP** |

## После фикса (delivery_unknown, no blind resend)
| Сценарий | result | status | anchor | any_dup |
|---|---|---|---|---|
| full_success | succeeded | succeeded | 1x | ok |
| error_before | delivery_unknown | delivery_unknown | 0x | ok |
| partial_success | delivery_unknown | delivery_unknown | 1x | ok |
| unknown_result | delivery_unknown | delivery_unknown | 1x | ok |
| crash_after_send | delivery_unknown | delivery_unknown | 1x | ok |

## События (single-emit сохранён)
- Для каждого сценария с ошибкой: ровно **1** `video.retry` (status=
  delivery_unknown), **0** `video.delivery_failed`, **0** `video.delivered`.
- `claim()` **не** авто-реклаймрует `delivery_unknown` → нет зацикливания.
- `FloodWait` на альбоме → `retry_wait` (запрос отклонён до доставки — retry
  безопасен), аналогично одиночному видео.

## Главный инвариант
**Ни один элемент, достоверно доставленный, не отправляется повторно из-за
ошибки остальных.** Если результат неясен → `delivery_unknown` + явное
«Отправить ещё раз», а не безусловный повтор.
