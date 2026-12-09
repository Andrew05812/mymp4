# mymp4 3.9.0 — Requirements Traceability (FR-01…FR-11)

Трассируемость: каждое функциональное требование → код/коммит → unit-тест → E2E →
честный статус верификации. Статусы: `VERIFIED` (реальный прогон/живые данные),
`VERIFIED-LOCAL` (код + локальные unit/E2E, без real-TG), `VERIFIED-PROD-DATA`
(сверено с живой БД прода, read-only), `PARTIAL`.

## Матрица

| FR | требование | код / коммит | unit-тест | E2E | статус |
|---|---|---|---|---|---|
| 01 | Навигация + честные ссылки (source→post→оригинал в TG; публичный → `t.me/<user>/<msg>`, приватный → `None`+reason) | `app/core/links.py`; `a85d53f` | (в составе) | `tests/e2e/e2e_392_navigation.py` (15/15, local in-process) | **VERIFIED-LOCAL** (real-TG навигация не гонялась) |
| 02 | Очередь: delete/retry/cancel/verify-retry; 3-стороннее различение (queue item vs mymp4 post vs оригинал в TG) | `app/core/queue.py`; `app/api/ops.py` `/api/queue*` | `tests/test_queue.py` | `tests/e2e/e2e_391_fr_verification.py` (23/23) | **VERIFIED-LOCAL** |
| 03 | Альбомы: один пост, items по message_id; кадры только для single videos | `app/core/posts.py` `capture_single`/`capture_album`; `app/core/frames.py` | (в составе) | `e2e_391` (фрагмент) | **VERIFIED-PROD-DATA** (31 реальный альбом) |
| 04 | Регенерация кадра (single videos; «другой кадр») | `/api/posts/{id}/regenerate-frame` (`ops.py:745`) | (в составе) | endpoint (e2e); FFmpeg frame gen (linux_compat 12/12) | **VERIFIED-LOCAL** (real-TG «другой кадр» не прогонялся отдельно → уточнить) |
| 05 | Подписи: один рендерер, preview == applied (keep/replace/prepend/append/remove) | `app/core/post_render.py` `render_post_caption` (line 32); `/api/posts/{id}/caption` (`ops.py:725`) | (в составе) | `e2e_391` | **VERIFIED-LOCAL** |
| 06 | Полный превью поста (source, link, rendered_caption, items) | `GET /api/posts/{id}` (`ops.py:694`) | (в составе) | `e2e_391`, `e2e_392` | **VERIFIED-LOCAL** |
| 07 | Per-post действия: caption/delete/regen/forward | `/api/posts/{id}/caption|delete|regenerate-frame`, `/api/forward-post` (`ops.py:827`) | (в составе) | `e2e_391` | **VERIFIED-LOCAL** |
| 08 | Топика / типы контента + совместимость | `/api/rules/source|category|global`, `/api/rules/preview` (`ops.py:302..348`); source/category settings | (в составе) | `e2e_391` (rules) | **PARTIAL** — `/api/topics` **нет** (топика задаётся настройками источника/категории); см. doc |
| 09 | Глобальный раздел «Предыдущие посты» + count == filter (q/kind/source) | `app/core/posts.py` `_where_posts`/`list_posts`/`count_posts`; `b7b840e`+`d1d6c9f` | (в составе) | `tests/e2e/e2e_390_global_posts.py` (12/12) | **VERIFIED-LOCAL** |
| 10 | Auth: open-access (любой TG-id через initData + общий пароль), 7-day grant, lockout 5×10, owner, revocation, §5 launcher bot | `app/core/password_auth.py`; `app/core/miniapp_bot.py`; `b7b840e`,`ed1a7b3`,`002e97f`,`aa24c33` | `tests/test_password_auth.py`, `tests/test_miniapp_bot.py` | `e2e_391` (auth) | **VERIFIED-LOCAL** (real-TG §5-поток не гонялся) |
| 11 | Multi-account: dedup-каталог по channel_id; app-user ≠ reading-account; история сохраняется; `is_primary` | `app/core/accounts.py` (`_ensure_primary`, `source_count`); `0890813` | `tests/test_accounts.py` (2 новых) | `e2e_391` (accounts) | **VERIFIED-LOCAL** (is_primary отдельно: `VERIFIED-PROD-DATA` — сверено с живой БД; real-TG импорт не гонялся) |

## Дефекты, найденные и исправленные в 3.9.0 (с тестами)

| # | FR / область | дефект | фикс | коммит | регрессионный тест |
|---|---|---|---|---|---|
| 1 | FR-11 | `is_primary` у id=1 никогда не ставился → UI не показывал «основной»/не скрывал delete | `_ensure_primary()` авторитетен (id=1→1, ост→0), идемпотентно чинит старые БД | `0890813` | `tests/test_accounts.py` (2) |
| 2 | FR-10 | регрессия инвертировала приоритет `state_of()` | восстановлен owner > revoked > blocked > allowed | `aa24c33` | `tests/test_password_auth.py` |
| 3 | §8 | одна общая sqlite3-соединение без сериализации → 500 под нагрузкой | `ThreadLocalConnection` (per-thread conn к одному WAL-файлу) | `0c0eb44` | `tests/test_concurrency_db.py` |

## Что НЕ вошло (границы)

- **Нет второго авто-публикующего бота** — mymp4 остаётся единственным
  self-contained bot/parser. FR-10 §5 — это опциональный **launcher** (только
  открывает Mini App), не авто-публикатор, без жёсткой зависимости от будущего бота.
- **Реальная multi-account (FR-11) / реальная доставка альбомов (FR-03) / §5-поток
  (FR-10)** на реальном TG-аккаунте — не прогонялись в этой сессии (нужна сессия
  владельца/тестовый аккаунт); закрыто на уровне кода + локальных E2E + живых данных.
  См. [`telegram-integration.md`](./telegram-integration.md).
