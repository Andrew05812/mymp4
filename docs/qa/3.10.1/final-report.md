# Final Report — mymp4 3.10.1

**Коммит:** `2976594` (origin/main) · **Деплой:** 2026-12-11 21:19 MSK, финальный 2026-12-12 ·
**Схема:** v10 → **v11** · **routing_mode:** `legacy` (без изменений)

Статусы: `VERIFIED` (реальный прогон/живые данные) · `VERIFIED-LOCAL` (код +
unit/E2E) · `VERIFIED-PROD-DATA` (сверено с живой БД, read-only) ·
`PARTIAL (real-TG)` · `BLOCKED` (честно).

## FR-01…FR-11 — матрица (после 3.10.1)

| FR | Требование | Доказательство | Статус |
|---|---|---|---|
| 01 | Навигация + честные ссылки (public → `t.me/…`, private → None+reason) | `e2e_392` в составе 387; **3.10.1 closeout: queue/history → «Открыть пост»** (enrichment `/api/events` + `queue_task_id`/`post_id`, E2E-контракт) | **VERIFIED-LOCAL** |
| 02 | Очередь: delete/retry/cancel, 3-стороннее различение | `e2e_391` (FR-02 блок, 8 checks) + живая очередь (**816 succeeded / 0 pending / 8 dead_letter**, max id 800+) | **VERIFIED** (prod-данные) |
| 03 | Альбомы: один пост, items, кадры только single videos | `e2e_391` + 31 реальный альбом в prod | **VERIFIED-PROD-DATA**; real-TG `send_album` через processor — BLOCKED (policy, см. FR-08) |
| 04 | Регенерация кадра (single videos; guards) | `e2e_391` (FR-04 guards, 4 checks) + ffmpeg tests в 387; **closeout: real-TG regenerate (post 404 → frame 12.6s) + auto-frame после первого просмотра (post 367, 0.4s)** | **VERIFIED** (prod) |
| 05 | Подписи: preview == applied (5 modes) | `e2e_391` (parity) + `test_3101` per-Topic caption | **VERIFIED-LOCAL** |
| 06 | Полный превью поста (source, link, caption, items) | `e2e_391` (FR-06, 4 checks) | **VERIFIED-LOCAL** |
| 07 | Per-post действия: caption/delete/regen/forward | `e2e_391` + forward-сьют (test_api_370) в 387 | **VERIFIED-LOCAL** |
| 08 | Топики/типы контента + совместимость; **Topics FR-08** | 3.10.0: R1–R12 VERIFIED-LOCAL (см. 3.10.0/requirements-traceability). **3.10.1: R13 разблокирован** — real-TG `reply_to`-доставка в форум-топик (msg 18) + **целый альбом в forum topic** (topic 7); `allow_text` (v11) + album-typing + PREVIEW==SEND — 16 новых тестов | **PARTIAL (real-TG)**: transport PASS (forum/group/channel/album); multi-dest processor — BLOCKED (policy) |
| 09 | Глобальный раздел «Предыдущие посты» + count==filter | `e2e_390` (12/12) | **VERIFIED-LOCAL** |
| 10 | Auth: initData, пароль, lockout, owner, §5 launcher | `test_password_auth`, `test_miniapp_bot`, e2e_375_auth в 387; prod: 401 без initData | **VERIFIED-LOCAL** (real-TG §5-поток — BLOCKED как в 3.9.0) |
| 11 | Multi-account: dedup, app-user ≠ reading-account, is_primary | `e2e_391` (FR-11, 5 checks) + prod `is_primary` (id=1) | **VERIFIED** (prod-данные); real-TG 2-й импорт — BLOCKED |

## Real-TG (новое в 3.10.1 + closeout 2026-12-12)

- Forum topic / group / channel — **доставлено** (server-assigned msg id 18/11/11).
- **Целый альбом** (media group) в forum topic «Альбомы» — **доставлен** (deployed forward path, `reply_to=7`); read-back: `media_group_id 14376130829166242`.
- **Read-back — ВЫПОЛНЁН** (2026-12-12): root-cause «CF-1010» снят — это UA-ban Bot API, корректный UA `mysw-telegram-bot/1.0` (мастер-документ §2.1). `getUpdates` через Worker A подтвердил текст в forum topic (msg 18), группе (msg 11), фото (msg 14), **видео original (msg 15, forwarded from mymp4bot)**.
- **Telethon 1.45 compatibility (delivery_unknown root-cause, 2 commits):** (1) `client.get_message()` удалён в 1.45 → `_get_single_message()` shim (`2a3f3af`); (2) `reply_to` удалён из `client.forward_messages()` в 1.44+ → `_forward_original()` через raw `ForwardMessagesRequest` (`a3da810`). До фиксов original-mode фото проходили, но video/document падали в `delivery_unknown`; после — **video→group и doc→channel original: ok:true, forwarded:1** (prod).
- Подробности: [real-telegram-acceptance.md](real-telegram-acceptance.md),
  [topics-production-acceptance.md](topics-production-acceptance.md).

## Reliability — degraded startup (closeout 2026-12-12)

Incident: DC2 route (общий Flowseal/CF fallback) недоступен 20+ минут — старый
startup (`await client.connect()` без ограничения) держал HTTP-порт закрытым:
**весь Mini App, очередь и мониторинг были down вместе с прокси**.
Фикс (`744023a`+`2976594`): ограниченный первичный connect (TG_CONNECT_TIMEOUT=30s),
после таймаута API поднимается в **degraded mode** (telegram_connected=false,
queue worker gated), фоновый lifecycle-цикл доводит подключение; session-level
ошибки (AuthKeyError и т.п.) остаются fatal как раньше. Реально проверено на
production: degraded-старт в 01:33:55, auto-connect в 01:34:39, NRestarts=0.
`/api/state` теперь отдаёт живое поле `telegram` для connection-pill фронтенда.

## P0 Mini App

Root cause: menu button → нестабильный Worker B (CF edge TLS-hang 3/5).
Фикс: menu button → **Funnel** `https://mysw.taildbba3c.ts.net/` (3/3, ~15ms).
Цепочка (bot URL → FastAPI → initData → API) верифицирована:
[miniapp-access-diagnostics.md](miniapp-access-diagnostics.md).

## Reliability

- Pre-deploy backup: `tg-video-20261211-211849.sqlite3` (1,097,728 B, integrity ok).
- Backup ⊆ live data: 0 потерянных posts/queue — restore-able.
- **FK violation устранён** (`sources.channel_id=1` scratch-row, 0 refs → delete); `PRAGMA foreign_key_check` — пусто.
- `data/data.db` → mode 600 (hardening).
- Daily timer `tg-video-backup.timer` активен (next 03:20 MSK).
- Service: active, NRestarts=0, healthz ok, telegram_connected=true.
- [reliability-and-backups.md](reliability-and-backups.md)

## Regression (полный список — [regression-report.md](regression-report.md))

Windows **423 passed / 2 skipped** (closeout: +FR-01 nav E2E, +2 degraded-startup,
+Telethon-1.45 compat tests) · Linux Docker **exit 0** · ruff clean ·
frontend **19/19** · E2E 390/391/392/393 **ALL PASS** · visual QA **387/0/167/0**.

## Security

Auth 401-проbes, права (.env/session 600, db 600), git без секретов,
SQL параметризован, monitoring без утечек — [security.md](security.md).

## Остатки (честно)

1. **Multi-destination processor на реальном TG** — policy-blocked (требует временного `routing_mode=topics` + dedicated-канала). Альбом-доставка в forum topic уже подтверждена real-TG через deployed forward path.
2. **Worker B** CF edge instability + **Worker A `getWebAppInfo` 404** (whitelist методов воркера) — инфраструктурные (GMKtec DevOps); Funnel является primary, Worker B — fallback.
3. **Physical Mini App open** в Telegram пользователя — USER_ACCEPTANCE_REQUIRED.
4. Real-TG §5-launcher (FR-10) и 2-й real-TG импорт (FR-11) — BLOCKED как в 3.9.0 (нужна вторая живая сессия).
5. **DC2-уязвимость общего Flowseal-контура** — внешний (GMKtec DevOps); с 2026-12-12 mymp4 переживает такие окна в degraded mode (см. выше), но доставка на время окна приостанавливается (durable queue).
