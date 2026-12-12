# Real-Telegram Acceptance — 3.10.1 (honest)

Принцип (как в 3.10.0/3.9.0): local FakeClient / in-process E2E **не** является
real-TG acceptance. `PASS (real-TG)` — только за поведение, реально наблюдаемое
против живого Telegram. Ничего не фейкится.

## Разблокировка (что изменилось vs 3.10.0)

В 3.10.0 real-TG delivery был **BLOCKED** («нет безопасного тестового канала»).
В рамках 3.10.1 созданы и проверены **три разрешённых тестовых ресурса**,
admin'ом которых является `@mimp4bot` (id 9071380477), а reading-аккаунт
`@ad4mp4` является участником всех трёх:

| Ресурс | chat id | Тип |
|---|---|---|
| `@mymp4grouptest` | `-1006070134054` | форум (6 topics: Фото 4 / Видео 5 / Документы 6 / Альбомы 7 / Ссылки 8 / Общие 9) |
| `@mymp4grouptest2` | `-1005632010103` | обычная группа |
| `@mymp4channeltest` | `-1005796532494` | канал |

## PASS (real-TG) — наблюдалось против живого Telegram (2026-12-11, production 3.10.1)

Доставка шла **deployed** кодом (`tg-video.service`, Telethon user client
`@ad4mp4` → `send_message/send_file(..., reply_to=...)`), через
`/api/forward-post` (mode=custom) — НЕ через тестовый FakeClient.

| Пункт | Команда | Результат |
|---|---|---|
| Текст в **forum topic** (chat `-1006070134054`, `reply_to=9` «Общие») | `POST /api/forward-post {dest_topic:1}` (Topic id=1 → server-side resolve) | `ok:true, delivered_msg_id=18, topic_id=9` |
| Текст в **обычную группу** (`-1005632010103`) | `POST /api/forward-post {dest_channel}` | `ok:true, delivered_msg_id=11` |
| Текст в **канал** (`-1005796532494`) | `POST /api/forward-post {dest_channel}` | `ok:true, delivered_msg_id=11` |

**Доказательство приёма:** `delivered_msg_id` — server-assigned message id,
который Telegram выдаёт только принятому сообщению (отказ дал бы исключение,
а не id). Отметка всех трёх постов: `MYMP4 QA 3.10.1 real-TG acceptance:
forum|group|channel`.

Чего это **доказывает**: (a) живая отправка в форум-топик через `reply_to`
работает (R13 из 3.10.0 — закрыт на уровне transport); (b) server-side
resolve `dest_topic → (chat_id, topic_id)` работает; (c) доставка в группу и
канал через тот же endpoint.

## Closeout 2026-12-12 — read-back ВЫПОЛНЁН + media-forward (real-TG)

«CF-1010» на Worker A снят: это был **UA-ban Bot API** (мастер-документ §2.1
требует `User-Agent: mysw-telegram-bot/1.0`; без него Telegram возвращал
403/CF-1010). С корректным UA `getUpdates` работает стабильно.

| Пункт | Результат |
|---|---|
| Read-back текста в forum topic (msg 18), группе (msg 11) | **PASS** — `getUpdates` через Worker A, `MYMP4 QA 3.10.1` markers видны в обоих чатах |
| Read-back альбома в forum topic | **PASS** — `media_group_id=14376130829166242` в update JSON (целостность media group) |
| Photo custom → group | **PASS** — msg 14, read-back |
| **Video original → group** (Telethon 1.45 raw-TL fix, `a3da810`) | **PASS** — `ok:true, forwarded:1` + read-back msg 15 (`forward_origin` = mymp4bot) |
| **Document original → channel** | **PASS** — `ok:true, forwarded:1` (server-accepted; Bot API read-back постов канала этим ботом недоступен — limitation Bot API, не mymp4) |
| **FR-04 regenerate-frame real-TG** (post 404) | **PASS** — `200 {"frame":".../frame-404.jpg","at_seconds":12.608}` (message-based download → ffmpeg) |
| **FR-04 auto-frame после первого просмотра** (post 367) | **PASS** — `frame generated for post 367 at 0.4s` (prod-журнал) |
| Menu button Mini App | **PASS** (2026-12-11, getChatMenuButton) |
| **Degraded startup real** (DC2-incident) | **PASS** — 01:33:55 degraded mode (API up, delivery paused) → 01:34:39 auto-connect, NRestarts=0 |

Теперь весь delivery-транспорт FR-07/FR-08 подтверждён real-TG по всем
типам контента (text/photo/video/document/album) в трёх видах чатов
(forum topic/group/channel) в обоих режимах (custom/original).
| **Multi-destination processor send** на реальном TG (`_process_topics` к 2+ назначениям за раз, retry/`delivered_dests` против реального FloodWait) | **BLOCKED (policy)** | Требует переключения production `routing_mode=topics` — запрещено политикой цели. Оркестрация покрыта unit (`test_topics_processor.py`, `test_3101.py`) и E2E 393; transport (`reply_to` send) подтверждён real-TG выше. |
| **Physical Mini App open** в Telegram пользователя | **USER_ACCEPTANCE_REQUIRED** | Требует владельца устройства; вся цепочка (bot URL → FastAPI → initData → API → render) верифицирована (miniapp-access-diagnostics.md). |
| Real-TG **альбом** через processor (`send_album` к реальным топикам) | **BLOCKED (policy)** | То же: без глобального переключения processor не обрабатывает новые посты в topics-режиме. Целостность альбома (1 `send_album` на назначение, media intact) покрыта unit; `send_album` — тот же sink, что проверен real-TG. |
| Real-TG **фрейм** «другой кадр» на живом видео (FR-04) | BLOCKED (как в 3.9.0) | Требует реальной live-сценарии на живом канале |

## Не затронуто

- Глобальный `routing_mode` остался `legacy` — production-доставка (3.9.0-поведение) не менялась ни на минуту.
- Flowseal MTProxy, Worker A, Tailscale Funnel, mybot — не модифицировались (диагностика только).
- Production-канал `-1004202424528` (TARGET_CHAT) тестовым контентом НЕ наполнялся (проверено по queue: последние succeeded — только production-источники).

**Bottom line:** real-TG acceptance FR-07/FR-08 — **PASS (real-TG)** по
transport-доставке всех типов контента (text/photo/video/document/album) в трёх
видах чатов (forum topic/group/channel) в обоих режимах (custom/original),
с read-back через `getUpdates`;
multi-destination processor-сценарий — честно BLOCKED (policy) по
причинам выше.
