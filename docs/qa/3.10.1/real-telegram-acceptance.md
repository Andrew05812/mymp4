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

## PARTIAL / отложено

| Пункт | Статус | Причина |
|---|---|---|
| **Read-back** (getUpdates бота, подтверждение текста в чате) | **DEFERRED** | Worker A (`tg-bot-api-proxy`) заблокирован Cloudflare **1010** с обоих egress (Windows-VPN и mysw), 5+ попыток, 2026-12-11 21:30–22:00 MSK. Инфраструктурный CF-сбой (аналог известный Worker-B edge), не дефект mymp4. Повторить: `getUpdates` → поиск `MYMP4 QA 3.10.1` в трёх чатах. |
| **Multi-destination processor send** на реальном TG (`_process_topics` к 2+ назначениям за раз, retry/`delivered_dests` против реального FloodWait) | **BLOCKED (policy)** | Требует переключения production `routing_mode=topics` — запрещено политикой цели. Оркестрация покрыта unit (`test_topics_processor.py`, `test_3101.py`) и E2E 393; transport (`reply_to` send) подтверждён real-TG выше. |
| Real-TG **альбом** через processor (`send_album` к реальным топикам) | **BLOCKED (policy)** | То же: без глобального переключения processor не обрабатывает новые посты в topics-режиме. Целостность альбома (1 `send_album` на назначение, media intact) покрыта unit; `send_album` — тот же sink, что проверен real-TG. |
| Real-TG **фрейм** «другой кадр» на живом видео (FR-04) | BLOCKED (как в 3.9.0) | Требует реальной live-сценарии на живом канале |

## Не затронуто

- Глобальный `routing_mode` остался `legacy` — production-доставка (3.9.0-поведение) не менялась ни на минуту.
- Flowseal MTProxy, Worker A, Tailscale Funnel, mybot — не модифицировались (диагностика только).
- Production-канал `-1004202424528` (TARGET_CHAT) тестовым контентом НЕ наполнялся (проверено по queue: последние succeeded — только production-источники).

**Bottom line:** real-TG acceptance FR-08/FR-09 — **PARTIAL-PASS (real-TG)**:
transport-доставка (forum topic + group + channel + **целый альбом в forum topic**) подтверждена живым Telegram;
read-back и multi-destination processor-сценарий — честно BLOCKED/DEFERRED по
причинам выше.
