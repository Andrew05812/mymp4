# mymp4 3.10.1 — QA & Release Documentation

**Коммит:** `73f1f75` · **Деплой:** 2026-12-11 21:19 MSK (mysw) · **Схема БД:** v11
**Production routing_mode:** `legacy` (НЕ переключался — по политике безопасности)

## Что релиз делает

Patch-релиз корректности FR-08 (Topics) + безопасная real-TG acceptance:

| # | Фикс | Файлы |
|---|---|---|
| 1 | Альбомы маршрутизируются как тип `album` (раньше — тип первого элемента, `allow_album` никогда не срабатывал) | `app/core/processor.py`, `app/core/rules.py` |
| 2 | Политика `allow_text` для text/link-постов (тип `other`; conservative default OFF; nullable column v11) | `rules.py`, `topics.py`, `db.py` (v11), `schema_v5.py`, `importexport.py` |
| 3 | **PREVIEW == SEND**: подпись каждого назначения рендерится политикой ТОГО ТОПИКА, что его выбрал (общий `preview_caption(vars_)`) | `processor.py`, `topics.py`, `ops.py` |
| 4 | `/api/forward-post` поддерживает `dest_topic` (server-side resolve chat + forum `reply_to`, fallback `TARGET_CHAT`); ручные пересылки — audit-only (убран «фантомный» queue-задачка, dead-letter'ившаяся на re-fetch) | `ops.py`, `api/__init__.py`, `app.py` |
| 5 | Queue: correlation-dedup → одна задача на альбом-группу | `queue.py`, `app.py` |
| 6 | UI: чекбоксы «Текст» (правила + форма Топика); диалог пересылки — каналы + включённые Топики | `ui-ops.js`, `ui-posts.js`, `index.html` (cache-bust) |

## Документация

| Файл | Содержимое |
|---|---|
| [final-report.md](final-report.md) | FR-01…FR-11 матрица с честными статусами |
| [real-telegram-acceptance.md](real-telegram-acceptance.md) | Real-TG acceptance (forum topic / group / channel) — впервые НЕ BLOCKED |
| [miniapp-access-diagnostics.md](miniapp-access-diagnostics.md) | P0: Mini App не открывался — root cause + фикс (Funnel) |
| [topics-production-acceptance.md](topics-production-acceptance.md) | Safe-mode acceptance на production (без глобального переключения) |
| [regression-report.md](regression-report.md) | Полный regression: Windows/Linux/frontend/ruff/E2E/visual |
| [deployment-report.md](deployment-report.md) | Деплой 3.10.1: бэкап → pull → restart → верификация |
| [reliability-and-backups.md](reliability-and-backups.md) | Backup/restore верификация, FK-фикс, monitoring |
| [security.md](security.md) | Security audit: auth, секреты, SQL, права |

## Ключевые результаты (сводка)

- Regression (closeout 2026-12-12): **418 passed / 1 skipped** (Windows) · **exit 0** (Linux Docker) · ruff clean · frontend **19/19** · E2E 390/391/392/393 **ALL PASS** · visual QA **387 checks / 0 failed / 167 shots / 0 console**.
- Real-TG (безопасный режим): доставка в **forum topic** (`reply_to=9`, msg id 18), **группу** (msg 11), **канал** (msg 11) + **целый альбом (media group) в forum topic** (`reply_to=7`) — server-assigned ID = подтверждение приёма Telegram.
- Production: active, NRestarts=0, schema 11, `legacy` mode без изменений, данные растут (posts 349→359), FK-нарушение устранено, `data.db` → 600.
- Read-back через Bot API — **выполнен 2026-12-12** (root-cause «CF-1010» = UA-ban; корректный UA `mysw-telegram-bot/1.0`): text/photo/video original подтверждены `getUpdates`, альбом — по `media_group_id`.
