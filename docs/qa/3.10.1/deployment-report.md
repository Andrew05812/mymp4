# Deployment Report — 3.10.1 (mysw)

**Дата/время:** 2026-12-11 21:18–21:20 MSK · **Оператор:** tg-video DevOps agent
**Сервер:** GMKtec K12 (`mysw`), `/home/adelf/projects/tg-video`, `tg-video.service`

## Порядок (все шаги выполнены)

1. **Git preflight:** local == server == origin/main `2598467`; working tree чистый.
2. **Pre-deploy backup:** `tg-video-20261211-211849.sqlite3` (1,097,728 B;
   `integrity_check: ok`; schema 10; posts 349 / queue 793 / sent 726 / sources 11).
3. **Регрессия ДО деплоя:** Windows 387/1, Linux Docker exit 0, ruff clean,
   frontend 19/19 (E2E/visual — после, на том же коде).
4. **`git pull --ff-only`:** `2598467 → 73f1f75` (fast-forward, без переписи).
5. **`sudo systemctl restart tg-video.service`.**
6. **Верификация (post-deploy):**

| Проверка | Результат |
|---|---|
| `systemctl is-active` | `active` |
| `NRestarts` | **0** (стабильно после деплоя) |
| `curl 127.0.0.1:8080/healthz` | `{"status":"ok","telegram_connected":true}` |
| schema_version | **11** |
| `allow_text` в source_settings/category_settings/topics | present (×3) |
| `routing_mode` | absent → **legacy** (поведение 3.9.0-доставки без изменений) |
| `integrity_check` / `foreign_key_check` | ok / **пусто** (после FK-фикса) |
| journalctl | только штатный CancelledError graceful-shutdown воркера при stop |

## Данные (до → после, read-only сверка)

- posts: 349 → 359 (живой parser работает, только рост)
- queue: total rows 793 (backup) → 800 (live, live parser enqueued new posts); current split 793 succeeded / 7 dead_letter / 0 pending; dead_letter +2 = historical source `-1003991024816` (upstream deleted messages), not 3.10.1
- sources: 11 → 10 (удалена scratch-row `channel_id=1`, 0 refs, FK-фикс)
- topics: 0 → 1 (QA-топик id=1, **disabled** после acceptance)
- backup ⊆ live: 0 потерянных id (posts, queue)

## Rollback (не использовался; доступен)

v11 — строгий надмножество v10. Откат к `2598467` (3.9.1) безопасен для данных:
старый код игнорирует `allow_text` и `routing_mode=topics`; либо restore
`tg-video-20261211-211849.sqlite3` (проверенный, integrity ok).
