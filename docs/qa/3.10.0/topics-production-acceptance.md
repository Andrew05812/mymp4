# Topics Production Acceptance (3.10.0 goal, executed 2026-12-11 on 3.10.1)

> Полный документ: [`../3.10.1/topics-production-acceptance.md`](../3.10.1/topics-production-acceptance.md)

**Политика соблюдена:** production `routing_mode` **не переключался**
(оставлен `legacy` на всё время).

**Метод:** safe-mode — deployed endpoint `/api/forward-post` с `dest_topic`
(server-side resolve chat + forum `reply_to`), тот же Telethon sink, что и
processor.

**Результат (production, real Telegram):**

| Доставка | Результат |
|---|---|
| Forum topic `-1006070134054`, reply_to=9 | `ok, msg id 18` |
| Группа `-1005632010103` | `ok, msg id 11` |
| Канал `-1005796532494` | `ok, msg id 11` |
| **Целый альбом** в forum topic «Альбомы» (`reply_to=7`) | `ok, topic_id=7` (media group, round 2) |

Server-assigned message IDs = подтверждение приёма Telegram.

**Очистка:** QA-топик disabled, scratch-row удалена (FK check пусто),
production-канал тестовым контентом не наполнялся.

**Остаток (honest):** read-back через Bot API отложен (Worker A CF-1010,
инфраструктурно); multi-destination processor-сценарий policy-blocked
(требует временного `routing_mode=topics` + dedicated-канала).
