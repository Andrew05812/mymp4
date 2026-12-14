# 3.13.0 — Отчёт о тестировании (QA Report)

Дата: 14.12.2026. HEAD: `9858ebc`. Baseline: 3.12.0 @`17bb8609` (production).

## 1. Смысл релиза

3.13.0 — исполнение функциональных требований FR-01…FR-11: честность данных
(доставка, дубли, альбомы), полноценная настройка подписей с единым
preview==send-конвейером, парольный доступ (FR-10), многоаккаунтность
(FR-11), навигация/дедуп/истории. Schema v12→v13 (строго аддитивная).
3.12.0 (поиск v12 + Range-стриминг) сохранён — обязательная регрессия.

## 2. Матрица тестирования

### 2.1 Unit/Integration (pytest)

| Запуск | Результат |
|---|---|
| Windows (`.venv`, CPython 3.12.4) | **552 passed, 2 skipped**, exit 0 |
| Linux (Docker `mp4linux-base:latest`) | **exit 0** (авторитетный) |

Новые/расширенные тесты 3.13.0:
- `tests/test_multiaccount_3130.py` — T3.2 (альбом >10: честно первые 10, warning),
  T5.1–T5.4 (per-account импорт, account-aware media, reassign queue, session_path).
- `tests/test_api_370.py` (расширен) — T2.1 (delivery_unknown), T2.2 (retry-guard 409),
  T2.3 (queue/history → post), T2.6 (ledger+dedup), T6.3 (параллельная регенерация 409),
  T1.4 (реальные даты), T1.1 (explicit caption, preview==send), T7.1/T7.2 (activity),
  T10.3 (delete + cancel_tasks).
- `tests/test_posts.py`, `tests/test_topics.py`, `tests/test_processor.py`,
  `tests/test_queue.py`, `tests/test_rules.py`, `tests/test_links.py`,
  `tests/test_capture.py`, `tests/test_miniapp_bot.py` (T4.x, 23 теста).
- `tests/test_search_3120.py` — регрессия поиска 3.12.0 (25+ проверок) + speed guard
  (warm-up + среднее по 3 итерациям; после оптимизации `_hydrate` ~15–21 ms на
  3 запроса × 1000 постов, порог 50 ms).

### 2.2 Frontend (node --test)

`node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` —
**48 pass / 0 fail** (T1.5 applyTemplate, T2.4 bulk delete, T6.2 invalidateThumb,
T7.3 keyword modes, T8.2 route-preview, T9.x контракты).

`node --check` на всех touched JS — OK.

### 2.3 E2E (Playwright + Chromium, фикстура = реальное FastAPI-приложение)

`tests/e2e/e2e_3120_search_stream.py` (расширен для 3.13.0):
- поиск: полный/частичный номер, кириллица, УПЕР-кейс, midword, no-match,
  нет stale-результатов — 7/7;
- одиночное видео: decode+playback, seek → Range-протокол (Chromium-HTTP-cache-aware:
  полностью закэшированный файл честно не повторляет запрос — Range доказан начальной
  загрузкой `bytes=0-`), close/reopen с новым ticket;
- альбом: 2-й вложение декодировано+сыграно БЕЗ полного докачивания
  (транспортные счётчики фикстуры: `stream_calls` только запрошенный слайс);
- **T1.1 3.13.0**: пост 7313 с explicit-шаблоном «Пост {date}: {original_caption}» —
  сервер (GET /api/posts/{id}) рендерит `Пост 14.12.2026: оригинальный текст поста 3.13.0`,
  браузерный preview показывает тот же текст (preview==send, 2/2).

Итог E2E: **OK: true, 21/21 checks, 0 console_errors.**

### 2.4 Production browser E2E (реальный prod, через SSH-туннель)

`tests/e2e/e2e_3120_prod_browser.py` против **production** (mysw, реальный
index.html v=3.13.0, реальный API, 544 реальных поста; SSH-туннель
127.0.0.1:18080→8080; auth = валидный signed initData, удалён после запуска):
**12/12 OK, RC=0** — `search_full_number_first`, `search_partial_number`,
`search_upper_cyrillic_parity`, `album_video_decoded`, `album_video_played`,
`seek_issued_new_range_start_gt_0` (seek 75% → новый Range со стартом > 0),
`streaming_used_206`, `probe_not_fully_downloaded` (200-проба не докачана),
`no_page_errors`, `preview_closed`. Контрольный пост №58837 (альбом,
видео pos=2, 13.88 МБ). → регрессия 3.12.0 на живом production подтверждена.

### 2.5 Найденные и починенные дефекты 3.13.0 (запоздалая находка на E2E)

1. **Рекурсивный рендер шаблона в preview** (`9858ebc`): `_caption_vars` подставлял
   `post.caption` как `{original_caption}`; для explicit-поста это САМ шаблон —
   preview показывал `Пост 14.12.2026: Пост {date}: {original_caption}`.
   Исправлено: `caption_original` (текст на момент захвата).
2. **Производительность `_hydrate`** (`9858ebc`): per-row `in r.keys()` на
   `sqlite3.Row` — убраны (v13-колонки гарантированы миграцией); 1000 строк
   ~30 ms → ~15 ms; speed guard стабилен (5/5 прогонов).

## 3. Security-проверки

- `session_path` не в API-ответах (явные списки колонок; T5.4, тест).
- Новые эндпоинты (`/api/topics/{id}/activity`, `/api/posts/{id}/queue-tasks`,
  `/api/caption/preview`, `/api/posts/{id}/delete`) — под тем же `auth_dep` (WebApp +
  password gate).
- Секретов в diff нет (проверено `git diff` перед каждым commit).
- Argon2id / lockout-лестница не тронуты (регресс-тесты проходят).

## 4. Схема v13 (аддитивная, надмножество v12)

| Объект | Изменение |
|---|---|
| `posts` | +`caption_explicit` INTEGER NOT NULL DEFAULT 0, +`caption_original` TEXT |
| `source_accounts` | новая таблица (source_id, account_id, imported_at) |
| `forwarded` | новая таблица-ledger (post_id, mode, dest_topic, dest_msg_id, sent_at, UNIQUE) |
| `sources` | `category_id` → nullable (импорт до категоризации) |
| `queue` | +`topic_id` INTEGER NULL (forum topic id назначения) |

Rollback: v13 — строгое надмножество v12: код 3.12.0 поверх v13 работает
(новые колонки игнорируются) ИЛИ restore бэкапа.

## 5. Остатки (честно)

- FR-11.10 real-TG two-account acceptance — **BLOCKED_OWNER** (сценарий:
  `android-acceptance.md`).
- T1.7 entities в custom-отправке — PARTIAL/LIMITATION (plain text).
- `truncated` — в API-контракте, визуальный маркер в UI не добавлен.
- Детали: `requirements-traceability.md` §«Не выполнено / ограничено».
