# Topics Production Acceptance — Safe Mode (3.10.1)

Цель: принять FR-08 (Topics) **на production** без риска для
production-доставки. Политика: **глобальный `routing_mode` не переключается**
(остался `legacy` на всё время).

## Метод: safe-mode (изолированный dispatch)

Вместо переключения режима используется **ручная пересылка** —
`/api/forward-post` (deployed endpoint, тот же Telethon sink, что и processor):

```
POST /api/forward-post {post_id, dest_channel, dest_topic?, mode:"custom"}
```

`dest_topic` резолвится **server-side** из строки `topics` (chat_id / TARGET_CHAT
fallback + forum `reply_to`) — клиент не знает про чаты.

## Ход прогона (2026-12-11, production)

1. **Подготовка:** 3 probe-поста (id 348/349/350) в тестовых источниках
   (ingest через реальный parser `@ad4mp4`); подписи заменены на
   `MYMP4 QA 3.10.1 real-TG acceptance: forum|group|channel`.
2. **Топик:** `POST /api/topics` → id=1, chat=-1006070134054, forum topic 9
   («Общие»), `allow_text=true`.
3. **Доставка (3 send):**
   - post 348 → `dest_topic:1` → `ok, delivered_msg_id=18, topic_id=9`
   - post 349 → группа -1005632010103 → `ok, delivered_msg_id=11`
   - post 350 → канал -1005796532494 → `ok, delivered_msg_id=11`
4. **Целый альбом (round 2):** post 360 (album) → `dest_topic:2` (forum «Альбомы», `reply_to=7`), mode=custom → `ok, topic_id=7` — media group (несколько media одной отправкой) доставлен в forum topic через deployed forward path.
5. **Read-back:** отложен (Worker A CF-1010) — см. real-telegram-acceptance.md.
6. **Очистка:** QA-топики id=1 и id=2 **disabled** (записи сохранены как evidence),
   scratch-row `sources.channel_id=1` удалена (FK violation устранён),
   production-канал не получал тестового контента (проверено по queue).

## Что это закрывает

- R13 (3.10.0): реальный `reply_to`-send в форум-топик — **PASS (transport)**.
- `dest_topic` resolve (chat + forum id) — PASS.
- Доставка в группу и канал через тот же endpoint — PASS.
- Audit-only recording: после 3 пересылок queue НЕ получил фантомных задач
  (до 3.10.1 каждая ручная пересылка плодила dead_letter «message not found»).

## Что остаётся policy-blocked

Multi-destination **processor** (`_process_topics`) против реального TG:
требует `routing_mode=topics` (запрещено). Покрыто unit/E2E (387 tests,
`test_topics_processor.py`, `test_3101.py`, e2e_393) + real-TG transport.

**Как снять блок (когда понадобится):** отдельный dedicated-канал с топиками
+ явное разрешение переключить `routing_mode=topics` на ограниченное время с
pause очереди.
