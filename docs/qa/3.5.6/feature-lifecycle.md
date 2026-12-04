# 3.5.6 — Поток видео: детект → доставка → обработка ошибок (P3/P4)

> Итерация 3.5.6. Проект: **mymp4** (бот `mysw_bot`, Mini App `mymp4`).
> Этот документ — проверка полноты жизненного цикла видео и найденного/исправленного дефекта.

## Цель

Проверить **весь** поток видео по коду и тестам:
детект → приём → очередь → доставка → история → ошибки → дедлёттер,
без фокуса только на паузе. Найти реальные разрывы и исправить ценные.

## Полнота потока (по коду + тестам)

| Этап | Реализация | Статус 3.5.6 |
|---|---|---|
| Детект (downloaded) | `_tg_video_handler` → `queue.enqueue` | ✅ работает, idempotency по `downloaded` (e2e `test_tg_downloaded_*.py`) |
| Приём (accepted/duplicate) | `queue.enqueue` → eventlog | ✅ `video.duplicate` / `video.filtered` |
| Очередь (pending) | `queue` + worker | ✅ recovery после рестарта (`queue.recovered`) |
| Доставка (delivered) | `processor._deliver` → `tg.send` | ✅ `video.delivered` |
| Временный сбой (retry) | `processor` → `queue.fail` | ✅ **исправлено в 3.5.6** (P4) — один `video.retry` |
| Необратимый сбой (dead_letter) | `processor` → `queue.fail(retries exhausted)` | ✅ **исправлено в 3.5.6** (P4) — один `video.dead_letter` |
| Фильтрация | rules → `video.filtered` | ✅ |
| История | `events` → Mini App «История» + бот «История» | ✅ |

## Найденный дефект (P4) и исправление

### Симптом
В истории для одного видео могли появляться **дублирующиеся / противоречащие** события:

- «Сообщение не найдено» (message not found): выдавались **два** события —
  `VIDEO_DEAD_LETTER` (из `queue.fail`) **и** `VIDEO_DELIVERY_FAILED` (явный `self._emit`).
- Временный сбой / FloodWait: выдавались `VIDEO_RETRY` (из `queue.fail`) **и**
  `VIDEO_DELIVERY_FAILED` (явный `self._emit`).

Пользователь в Mini App «История» видел временную ошибку как будто это
окончательный провал доставки (`delivery_failed` рядом с `retry`).

### Корень
`app/core/processor.py` дублировал эмит-лог: `queue.fail(...)` **уже** пишет
единственное событие-статус (retry / dead_letter по исчерпанию ретраев), а
processor **сверх того** явно эмитил `VIDEO_DELIVERY_FAILED` в тех же ветках.

### Исправление
Убраны избыточные `self._emit(...)` в ветках сбоя `processor.py` — единый эмитер
остался `queue.fail`. Семантика статус-машины очереди и API **не менялись**.

### Регресс-тесты (добавлены в `tests/test_processor.py`)
- `test_message_not_found_emits_single_dead_letter_event`
- `test_floodwait_emits_single_retry_event`
- `test_transient_error_emits_single_retry_not_failed`

## Доказательства

- **Полный pytest**: **133 passed** (было 130; +3 регресс-теста P4).
- **E2E** (`tests/e2e/e2e_356.py`, fixture `:8091`, Chromium): **6/6 passed**.
  - История рендерит retry как «Повтор отправки», lost — «Видео потеряно».
  - Инвариант в БД: временный сбой = **ровно один** `video.retry`, **ноль**
    `video.delivery_failed` (непосредственная проверка на seed-строках).
- Скриншоты: `p4_history_390.png` (и в `p5_*_history_390.png`).

## Честная граница проверки
- Исправление покрыто **реальной бизнес-логикой** (processor + queue) и
  **E2E-рендером** истории. Это **не** «клиент Telegram вручную нажал» —
  это проверка логики приложения и UI Mini App.
- Живой Telegram-доставщик (реальный канал/чат) в этой сессии **не** использовался
  (нет доступа к production источникам); поведение покрыто тестами и fixture.
