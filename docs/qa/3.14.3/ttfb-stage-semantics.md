# 3.14.3 §3 — семантика stage-диагностики TTFB (точное определение каждой точки)

Схема потока measurement:

```
HTTP route → auth → resolve → semaphore → iterator creation
    → first await (GetFile RPC) → Telegram chunk → generator yield → ASGI send
```

Все значения — **абсолютные elapsed миллисекунды от `route_entry`**
(`time.perf_counter()`, одна база на весь запрос). Интервальная задержка
etween stages = разница двух значений. Секреты (ticket, initData, заголовки,
содержимое сообщений) в журнал не попадают: `_fmt_stages()` рендерит только
`key=+int`.

## Опорный факт: как устроен Telethon 1.45.0 (проверено по установленному коду)

`TelegramClient._iter_download(...)` — ОБЫЧНЫЙ метод: вычисляет параметры и
возвращает объект `_DirectDownloadIter`/`_GenericDownloadIter` **без сетевых
вызовов**. RPC GetFile выполняется внутри ПЕРВОГО `__anext__()`
(`RequestIter.__anext__` → `_init`/`_load_next_chunk`). Отсюда два
правила терминологии:

- `iter_created` НЕ является началом GetFile-запроса;
- начало GetFile ≈ `first_await_start`; конец первого round-trip ≈
  `first_telegram_chunk`.

## Таблица точек

| Stage | Кто выполняет | Начало измерения | Конец (что зафиксировано) | Длительность = | Что доказывает | Чего НЕ доказывает |
|---|---|---|---|---|---|---|
| `route_entry` | FastAPI route (т0=0.0) | вход в `post_media` | — | — | база всех offsets | ничего само по себе |
| `auth_done` | route | после ветки ticket/initData-авторизации | момент после `auth_dep`/`_ticket_ok` | auth_done − route_entry | стоимость авторизации запроса | не измеряет время клиента до отправки запроса |
| `resolve_done` | route | после `_resolve_media` | msg resolved (account-aware) | resolve_done − auth_done | стоимость разрешения исходного сообщения (get_messages и т.п.) | не измеряет Telegram transfer |
| `sem_acquired` | route | после `sem.acquire()` (≤45 s) | слот получен | sem_acquired − resolve_done | ожидание concurrency-лимита (6 потоков) | не включает удержание семафора во время transfer |
| `iter_created` | `telegram_range_stream` | сразу после `_open_iter()` возврат | объект итератора создан | iter_created − sem_acquired | только локальная подготовка; СЕТИ НЕТ (Telethon 1.45) | это НЕ начало GetFile |
| `first_await_start` | `telegram_range_stream` | перед ПЕРВЫМ `await it.__anext__()` | цикл ждёт данных | first_telegram_chunk − first_await_start | **логическое время GetFile round-trip** (set-up + сеть + генерация на DC) | не отделяет(set-up итератора внутри Telethon от сети — пренебрежимо мал) |
| `first_telegram_chunk` | `telegram_range_stream` | первый `__anext__()` вернул чанк | байты пришли из Telethon | first_yield − first_telegram_chunk | локальная обработка/truncate чанка (ожидаемо ~0) | НЕ HTTP-байт |
| `first_yield` | генератор | ровно перед `yield` первого чанка | чанк передан потребителю (StreamingResponse) | asgi_send − first_yield | передача чанка в HTTP-слой + старт ASGI send | не момент фактической отправки в сокет |
| `asgi_send` | `TimedStreamingResponse` (обёртка ASGI `send`) | первый НЕПУСТОЙ `http.response.body` передан реальному `send` | **фактический первый HTTP-байт приложения** | asgi_send − sem_acquired | сквозной TTFB «сервер-стартовал-после-sem → ушёл в сеть» | не включает route/auth/resolve/sem (см.差的) и не включает внешнюю сеть клиента |

## ⚠️ Соотношение со СТАРЫМ (3.14.2) форматом — important

Старый формат (`stages=auth/first_chunk/first_http/iter_open/...`) фиксирует
`first_http` в момент **yield чанка генератором**, а не ASGI send. В новой
схеме это ровно `first_yield`; `asgi_send` — более поздняя точка, которой в
3.14.2 не существовало. Строки журнала, процитированные в
production-ttfb-analysis.md (зонд pre-deploy), имеют СТАРЫЙ формат и НЕ
содержат `asgi_send`. Значения новых точек на production на момент
closeout'а: **NOT_TESTED** (NEW_STAGE_PRODUCTION_VERIFICATION).

## Как читать журнал

Одна строка на запрос (при первом ASGI send):

```
media STREAM first byte post=664 pos=1 size=7083736 range=3541868-4066155 after 8202ms stages=asgi_send=+9123 auth_done=+3 first_await_start=+12 ...
```

- `after Xms` = asgi_send − sem_acquired (задержка transfer-части);
- Telegram-side latency = `first_telegram_chunk − first_await_start`;
- backend/HTTP overhead = `(asgi_send − sem_acquired) − (first_telegram_chunk − first_await_start)`;
- полный клиентский путь ≈ asgi_send (+ сеть клиента/edge — вне сервера).

Строка COMPLETE содержит `first_byte` от asgi_send (не от generator yield —
исправление терминологической ошибки 3.14.2, где `first_http`
измерялся в момент yield генератора).

## Ограничения (честно)

- `asgi_send` измеряет передачу сообщения реальному ASGI `send`
  (uvicorn), а не момент уходит ли байт в TCP-сокет — граница процесса
  uvicorn/ядро не Инструментируется намеренно (вмешательство не
  оправдано риском);
- значения не монотонны между РАЗНЫМИ запросами (это offsets одного
  запроса); внутри запроса монотонность гарантирована и протестирована;
- при ошибке до первого чанка поздние точки просто отсутствуют (частичный
  набор — протестировано);
- журнал не растёт на каждый чанк: одна строка first byte + одна COMPLETE.

## Тесты — `tests/test_stages_3143.py` (7/7) + обновлённые `test_stages_3142.py` (3/3)

Порядок и монотонность; отсутствие отрицательных значений; атрибуция
смоделированной 120ms задержки первого чанка ИМЕННО в интервал
first_await_start→first_telegram_chunk (<50ms в other gaps); разница
iter_created vs first_await_start; исключение Telethon до первого чанка
(частичные stages + close итератора); отключение клиента (close вызван);
реальный ASGI send через `TimedStreamingResponse` (206 + тела нетронуты);
строго числовой regex журнала; обратная совместимость kwargs.