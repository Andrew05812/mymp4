# Regression Report — 3.10.1

Дата: 2026-12-11; closeout 2026-12-12. Матрица: полный regression после кодовых изменений
(+ closeout: FR-01 nav, Telethon-1.45 compat, degraded startup).

| Слой | Команда | Результат |
|---|---|---|
| Unit + integration (Windows) | `.venv/Scripts/python.exe -m pytest -q -p no:warnings` | **423 passed, 2 skipped** (closeout 2026-12-12, полный прогон после 605ea30) |
| Linux (Docker) | `docker run -v C:/Users/Andre/projects/mymp4:/app mp4linux-base:latest … pytest -q` | **exit 0** (authoritative) |
| Lint | `.venv/Scripts/python.exe -m ruff check app/` | **All checks passed** |
| Frontend | `node --test tests/frontend/` | **19/19 pass** |
| E2E global posts | `pytest-free: tests/e2e/e2e_390_global_posts.py` | **ALL PASS** |
| E2E FR-verification | `e2e_391_fr_verification.py` (FR-02/04/05/06/07/08/11) | **ALL PASS** |
| E2E navigation | `e2e_392_navigation.py` (честные ссылки) | **ALL PASS** |
| E2E Topics | `e2e_393_topics.py` (CRUD, preview, history) | **0 failed** (21 checks) |
| Visual QA (Playwright) | `visual_qa.py --base 127.0.0.1:8092` (fixture 3.10.1) | **387 checks / 0 failed / 167 shots / 0 console** |

## Новые тесты 3.10.1 (`tests/test_3101.py`, 16)

| Тест | Что доказывает |
|---|---|
| `test_rules_evaluate_album_type_uses_allow_album` | тип `album` → `allow_album` (photo-only policy не матчит альбом) |
| `test_rules_evaluate_text_uses_allow_text_conservative_default` | `other` только при `allow_text`; дефолт OFF |
| `test_row_partial_allow_text_nullable` | NULL = «не задано» (default), 0 = явный OFF |
| `test_route_topics_album_and_text_types` | routing по новым типам |
| `test_preview_caption_accepts_vars_dict` | preview_caption с vars_ (общий путь preview/send) |
| `test_migration_v10_to_v11_adds_allow_text` | v10→v11: колонки, version, data intact |
| `test_migration_v11_idempotent` | повторный migrate idempotent |
| `test_queue_correlation_dedup_album` | одна задача на альбом-группу (correlation) |
| `test_processor_album_routed_as_album_type` | **фикс 3.10.1**: альбом (grouped) матчит allow_album-топик |
| `test_processor_caption_per_topic_policy_preview_equals_send` | **PREVIEW==SEND**: caption каждого dest == preview_caption его топика |
| `test_processor_text_post_routed_via_allow_text` | text → `other` → allow_text-топик |
| `test_processor_text_post_filtered_without_allow_text` | text фильтруется без allow_text |
| `test_forward_post_to_forum_topic` | dest_topic → chat + reply_to=9; **no phantom queue task** |
| `test_forward_post_to_topic_default_chat` | Topic без chat_id → TARGET_CHAT (server-known) |
| `test_forward_post_custom_mode_to_topic` | custom mode → send_message в топик (reply_to=9) |
| `test_forward_post_topic_not_found_or_disabled` | 404 (нет) / 409 (disabled) |

## Обновлённые тесты

- `tests/test_topics.py`: migration-тесты → `CURRENT_VERSION` (v11) + проверка
  `allow_text`-колонки в трёх таблицах.
- `tests/test_api_370.py`: FakeClient `forward_messages(..., reply_to=)`;
  forward-test утверждает `reply_to is None` для plain chat.
- `tests/e2e/fixture_app.py`: FakeClient принимает `reply_to`.

## База для сравнения

3.10.0: 371 passed / 1 skipped (Windows), Linux exit 0. 3.10.1: +16 тестов,
0 регрессий, 0 изменённых assert-значений базового поведения (legacy path
byte-for-byte сохранён — `test_legacy_mode_ignores_topics` проходит).

## Closeout 2026-12-12 (387 → 423)

| Тест | Что доказывает |
|---|---|
| `tests/test_3101.py` (+5, итого 21) | delivery_unknown observability (2), `/api/events` enrichment `post_id`/`queue_task_id` (FR-01 nav), plural-only `get_messages` compat (`_get_single_message`), raw-TL forward с/без topic (`reply_to=InputMessageID`/`None`) |
| `tests/test_telegram_resilience_20261212.py` (6, `605ea30`) | resilience-сьют на реальном entrypoint: degraded-старт с честным `telegram_connected=false`, восстановление в том же процессе (HTTP не рестартовался), transient drop в середине runs, SIGTERM во время outage |
| `tests/test_startup_degraded.py` (2) | **degraded startup**: (a) быстрые connect-сбои → API healthy при `telegram_connected=false`, auto-recovery на `true`, лог «degraded mode»; (b) медленный connect → bounded wait expires → degraded → connect доходит |
| `tests/e2e/e2e_392_navigation.py` (+2) | FR-01: строка очереди отдаёт `post_id`; event истории обогащён `post_id` (кнопка «Открыть пост») |
