# Acceptance Checklist — mymp4 3.7.1

Each criterion is mapped to the evidence that verifies it. ✅ = verified in this iteration.

## 1. Публикация

- ✅ **Все типы контента публикуются** (фото, видео, альбом, документ, ссылка, текст) — `post_capture.on_message` captures every type; E2E scenario A + `test_capture.py::test_single_text`.
- ✅ **Альбом — одна запись** (не дробится, порядок по `message_id`, ожидание полной группы) — `PostCapture` buffers by `(source_id, grouped_id)`; E2E scenario C ("3 grouped items become ONE album post", 3 items in order) + `test_capture.py::test_album_buffered_single_post`.
- ✅ **Реальные file_id** в `post_items` (для превью/миниатюр) — `posts.extract_media` reads `media.id`; E2E A ("post carries a real file_id") + `test_capture.py::test_single_photo_stores_file_metadata`.
- ✅ **Присвоение к категории (ручное) и к источнику** — existing `POST /api/posts/{id}/assign` + source filter; unchanged, still passing.

## 2. Мультиаккаунт

- ✅ **Аккаунты добавляются и имеют ID/session** — `POST /api/accounts` → `accounts` table (v8 adds `is_primary`/`last_error`/`last_connected`); E2E B.
- ✅ **Каждый аккаунт — независимый Telethon client, авторизация/QR** — `AccountManager` per-account clients; `login` start/poll (QR) endpoints; `test_account_manager.py` (connect, qr-login, per-account state).
- ✅ **Пауза/продолжить/отключить + live-статус** — `/disable`, `/enable`, `/disconnect` delegate to the runtime; `/api/accounts/live` reflects `connected`/`paused`/`error`; E2E B (live connected → pause reflected in live list).
- ✅ **Ошибки одного аккаунта не ломают других** — error isolation: a connect failure sets that account to `error` and re-raises to the caller; `test_account_manager.py::test_error_isolation` (A fails → B unaffected).
- ✅ **Центральный API** (`connect/pause/resume/disconnect/login/status`, первичный отдельно) — `ops.py` account endpoints + `set_primary_client`.
- ✅ **Один аккаунт — первичный** — `accounts.is_primary` (id 1 / first) is `True`; the main app client is bound to it via `set_primary_client`; `test_account_manager.py::test_primary_flag`.

## 3. Функциональность для пользователя

- ✅ **Форвард с собственным описанием** (не только "как оригинал") — `POST /api/forward-post` `mode: custom` re-sends with the rendered caption; E2E E + `test_api_370.py` forward tests.
- ✅ **Генерация кадров (только видео, не альбомы)** — `post_frames` (single `media=video` only); `test_post_frames.py` (8).
- ✅ **Редактирование описания (оригинальное/своё)** — `POST /api/posts/{id}/description` (keep/replace); `rendered_caption` reflects the mode.
- ✅ **Навигация (история → пост → источник)** — `openPosts`, preview, source link; E2E G.
- ✅ **Аутентификация (вход с БД, блокировки, сессия)** — `auth.status` + `auth.verify`; E2E D; `test_auth.py`.
- ✅ **5 ошибок = блокировка (не 1), уровни с сохранением, переживает рестарт** — `lock_level_for(fails)` (level 0 below 5, else `fails//5`, cap 10); locks stored in SQLite `access_attempts` → survives restart; E2E D ("4 wrong → not locked", "5th → locked", "correct password blocked while locked") + `test_password_auth.py` (13).
- ✅ **UI аккаунтов (список, статус, QR-логин, ошибка, пауза, удалить)** — `renderAccounts` live list with `connected`/`paused`/`error` dots, QR modal (`startAccountLogin`/`pollLogin`), pause/delete actions.

## 4. Надёжность и стабильность

- ✅ **E2E сценарии A–G** — `tests/e2e/e2e_371.py`, **23/23 passed** (real app + real UI, isolated transport).
- ✅ **Визуальная проверка во всех 7 точках (360/390/430/768/1024/1366/1920)** — `posts-360.png` … `posts-1920.png`.
- ✅ **Системная обработка ошибок и повторная обработка** — capture idempotency (`_seen` + `origin_msg_id` guard), FloodWait handling in the queue, honest disconnected/failed task states; `test_capture.py` idempotency tests.
- ✅ **Автотесты критических сценариев** — 238 pytest tests (capture, account_manager, password_auth, frames, forward, media, auth).

## 5. Документация

- ✅ **docs/qa/3.7.1/** — this report, the checklist, `KNOWN-LIMITATIONS.md`, screenshots.

## 6. Публикация в Git

- Pending at commit time: `git status` clean of secrets/runtime data (`.env`, `data/`, `.qa371/` all gitignored), meaningful commit, push to `origin/main`, remote verified.
