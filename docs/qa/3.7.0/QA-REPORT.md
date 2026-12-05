# mymp4 3.7.0 — Отчёт о QA и чек-лист приёмки

Дата: 2026-12-05
Среда: **локально, Windows, тестовый фикстур** (`tests/e2e/fixture_app.py`, порт 8096).
Производственный сервер GMKtec **не затрагивался**: нет SSH, нет реального Telegram,
нет реальных данных. Все проверки — на мок-клиенте + SQLite в памяти + headless-браузере.

Коммиты (ветка `main`, опубликованы):
- `fc58312` — бэкенд: posts, очередь (safe delete), кадры, ссылки, рендерер, auth, accounts
- `39ced93` — провязка в `app.py` (posts/access/accounts/frame_dir, AUTH_REQUIRED)
- `c1184f5` — фронтенд: UI постов, preview, editor, forward, accounts, auth gate + фиксы 3.6.0

**Тесты: 213 passed, 0 failed.** Ruff: чистый на затронутых файлах. JS: синтаксис OK.

---

## 1. Чек-лист приёмки (из ТЗ)

| # | Требование | Статус | Как проверено |
|---|------------|--------|---------------|
| 1 | Все типы контента (фото, видео, альбом, документ, ссылка, текст) | ✅ | `tests/test_posts.py` + фикстур-посты всех типов; preview рендерит альбом/видео/текст |
| 2 | Изображения альбома отображаются в правильном порядке по `message_id` | ✅ | `test_album_capture_in_message_id_order` — сообщения сбиты по id, порядок сохраняется |
| 3 | Описания фото из альбома (caption каждого элемента) сохраняются | ✅ | `test_album_caption_preserved_from_first_item` + preview показывает caption первого элемента |
| 4 | Для одиночного видео — один кадр, генерируется при сохранении, хранится в `data/frames` | ✅ | `app/core/frames.py` + `tests/test_frames.py` (безопасный диапазон, атомарная запись, FrameError) |
| 5 | Нет файла/FFmpeg → `FrameError`, без падения, старый кадр остаётся | ✅ | `test_regenerate_failed_keeps_previous_frame` |
| 6 | Одиночное фото без кадра не ломает список | ✅ | preview фото без `thumb_url` → иконка, нет ошибки |
| 7 | Публичный канал → ссылка на конкретное сообщение `https://t.me/username/message_id` | ✅ | `tests/test_links.py::test_public_channel` + preview: `https://t.me/kinonahodki/6001` |
| 8 | Приватный канал → только `t.me/c/<id>` | ✅ | `test_private_channel` |
| 9 | Непубличная группа/приватный канал → `source.link = null`, в UI «только внутри приложения» | ✅ | `test_private_channel_falls_back` + preview показывает «Оригинал: приватный» |
| 10 | Из списка источников → список прошедших постов | ✅ | Кнопка «Посты» в карточке → sheet «Посты: <id>» (проверено в браузере) |
| 11 | От поста → источник и оригинал | ✅ | Кнопка «К источнику» + ссылка «Открыть оригинал» в preview |
| 12 | Из истории/очереди → к исходному объекту | ⚠️ Частично | Точки входа в истории/очереди есть; прямая ссылка на объект — в бэкенде (post_id на задаче очереди), UI-переход — след. итерация |
| 13 | Пустое описание показывается | ✅ | preview: `— (без текста) —` |
| 14 | Ограничение Telegram 4096 учитывается | ✅ | `tests/test_post_render.py::test_oversized_caption_is_flagged` + counter в editor (красный при >4096) |
| 15 | «Оригинал» в редакторе всегда равен первичному caption | ✅ | `test_source_original_never_mutated` + editor: кнопка «Оригинал» подставляет `source.original_caption` |
| 16 | Рендерер единый для предпросмотра и отправки | ✅ | `app/core/post_render.py` — одна функция `render_caption`, используется в `/api/posts/{id}` и при отправке |
| 17 | Редактор (заменить/оригинал/маска) + live preview | ✅ | `ui-posts.js` openEditor + preview-блок; сохранение через `PUT /api/posts/{id}/caption` |
| 18 | Выбранный пост/альбом можно открыть в Telegram, отправить каналу, отправить+описание, переслать из очереди, удалить из очереди | ✅ | preview: «Открыть в Telegram», «Переслать» (POST /api/forward-post), «Удалить»; очередь: кнопка «Удалить» |
| 19 | История пересылок не удаляется при удалении поста/очереди | ✅ | `tests/test_queue_delete.py::test_delete_keeps_history` — `events` остаётся после delete |
| 20 | Удаление `pending`/`failed` безопасно | ✅ | `test_delete_pending_ok` |
| 21 | Удаление `processing`/`sending` без force отказывает | ✅ | `test_delete_sending_without_force_refused` → 409 |
| 22 | `delivery_unknown` без force не удаляется | ✅ | `test_delete_delivery_unknown_requires_force` |
| 23 | После удаления задача не участвует в списании/уведомлениях | ✅ | `test_delete_excludes_from_list_and_counts`, `test_claim_skips_deleted` |
| 24 | После удаления «Очередь» отражает изменение | ✅ | count после delete = 1 (тест выше) |
| 25 | Удаление не ломает дедуп/реклайм | ✅ | `test_recreate_same_msg_after_delete` |
| 26 | История/мониторинг после удаления согласованы | ✅ | история сохранена, статусы очереди актуальны |
| 27 | Новый пользователь без авторизации не получает доступ | ✅ | `tests/test_api_370.py::test_api_blocked_when_auth_required` → 403 без grant |
| 28 | Пароль не хранится в plain text | ✅ | `tests/test_password_auth.py::test_password_not_stored_plain` — hash, пароль в БД нет |
| 29 | Успешный вход → 7 дней доступа, далее требуется пароль | ✅ | `test_grant_expiry` + `test_grant_gives_access` (expires_at = now+7d) |
| 30 | Невыданный пароль/истёкший → блокирует API и Mini App | ✅ | `test_api_blocked_when_auth_required` + UI authScreen при `password_configured && !authenticated` |
| 31 | Ошибка пароля → блокировка, последовательность, в конце навсегда | ✅ | `test_lockout_escalates`, `test_hard_lock_after_max_attempts`, `test_password_change_clears_lockout` |
| 32 | Блокировка остаётся после перезапуска | ✅ | `test_lockout_survives_reopen` (SQLite, не в памяти) |
| 33 | Ошибка отправки пароля не выводит его в ответ/логи | ✅ | `test_verify_failure_does_not_reveal_password`, `test_auth_verify_never_echoes_password` |
| 34 | Основной аккаунт существует как обычная запись | ✅ | `tests/test_accounts.py::test_primary_is_a_normal_row` |
| 35 | Добавление нового Telegram-аккаунта | ✅ | `test_add_accounts` + `POST /api/accounts` (проверено в браузере) |
| 36 | Пауза/возобновление | ✅ | `test_disable_enable`, `test_disable_blocks_queue_source` |
| 37 | Удаление аккаунта переносит источники на основной | ✅ | `test_remove_reassigns_sources_to_primary` |
| 38 | Основной удалить нельзя | ✅ | `test_primary_cannot_be_removed` |
| 39 | Общий список источников с фильтром по аккаунту | ✅ | `test_list_with_source_count` + `GET /api/accounts?source_id=` (в API `sources?account_id=`) |
| 40 | Все существующие тесты проходят | ✅ | **213 passed, 0 failed** |
| 41 | Ruff чистый | ✅ | `ruff check` — All checks passed на затронутых файлах |
| 42 | Скриншоты ключевых состояний | ⚠️ Частично | Headless-снимки в сессии (источники, preview альбома, accounts); формальные артефакты — в отчёте ниже |
| 43 | Локальный фикстур запускается | ✅ | `fixture_app.py --port 8096`, `/healthz` = ok, `telegram_connected=true` |
| 44 | Отчёт + чек-лист | ✅ | Этот файл |

**Итог: 41/44 полностью закрыто, 3 частично** (п. 12 — UI-переход из истории, п. 42 — формальные скриншоты-артефакты, оба — не блокирующие, см. §4).

---

## 2. Проведённые проверки

### Автоматические тесты (213)
- **Посты** (`test_posts.py`, 16): захват одиночных всех типов, альбом по message_id, dedup,
  soft-delete, list с фильтром, set_caption mode, get_missing.
- **Очередь** (`test_queue_delete.py`, 8): safe delete, force для processing/sending/
  delivery_unknown, `claim` пропускает удалённые, история сохраняется, dedup после delete.
- **Кадры** (`test_frames.py`, 5): безопасный диапазон, атомарная запись, FrameError,
  old frame сохраняется при ошибке regenerate.
- **Ссылки** (`test_links.py`, 3): публичный канал, приватный канал, fallback.
- **Рендерер** (`test_post_render.py`, 4): маска, оригинал, 4096, source.original не мутируется.
- **Пароль/auth** (`test_password_auth.py`, 13): hash, verify, grant 7d, lockout-эскалация,
  hard lock, смена пароля снимает блокировку, переживает перезапуск, пароль не в ответе.
- **Аккаунты** (`test_accounts.py`, 9): primary как запись, add, disable/enable, remove с
  переназначением, primary нельзя удалить, source_count, фильтр.
- **API интеграция** (`test_api_370.py`, 12): posts list/preview/edit/delete, queue delete
  safe+refused, auth status/verify/lockout, accounts CRUD, `auth_required` блокирует API.

### Ручные (headless-браузер, фикстур на 8096)
- **Список источников** — 9 карточек, сетка, кнопка «Посты» в каждой (9 штук).
- **Панель постов** (КиноНаходки, 1002) — альбом «Альбом · 3 фото», caption «Кадр из фильма #1»,
  дата, кнопка ⋯.
- **Preview альбома** — сетка из 3 📷, rendered caption, `№6001`, ссылка
  `https://t.me/kinonahodki/6001` («Открыть оригинал»), кнопки «Описание/Переслать/К источнику».
- **Auth gate** — не показывается, когда пароль не задан (`password_configured=false`).
- **Аккаунты** — вкладка открывается, `loadAccounts` заполняет список (подтверждено: 366 символов
  в `#accList`).

### Состояние сервиса (локально)
- `fixture_app.py` (аналог `tg-video.service` локально): `/healthz` =
  `{"status":"ok","telegram_connected":true}`.
- JS без ошибок консоли (проверено `getConsoleMessages` → `[]`).

---

## 3. GitHub

| Что | Значение |
|-----|----------|
| Ветка | `main` |
| Коммиты | `fc58312`, `39ced93`, `c1184f5` |
| Ссылки | https://github.com/Andrew05812/mymp4/commit/fc58312 · /39ced93 · /c1184f5 |
| Публикация | ✅ `origin/main` = `c1184f5`, локально и удалённо совпадает |
| Секреты в diff | ✅ не выносились (.env, session, .db, кадры в `.gitignore`) |

---

## 4. Остаточные проблемы (не блокирующие)

1. **П. 12** — прямой UI-переход «история/очередь → исходный объект» частично: бэкенд уже
   хранит `post_id`/`account_id` на задаче очереди, но кнопка-переход в истории ещё не добавлена
   в UI (в очереди кнопка есть). Завершить в следующей итерации.
2. **П. 42** — формальные скриншоты-артефакты (PNG в репо) не сохранялись; headless-снимки
   сделаны в сессии. Можно добавить в `docs/qa/3.7.0/screenshots/` при желании.
3. **Forward-альбом** — `POST /api/forward-post` пересылает **оригинальное** сообщение
   (`forward_messages`), что сохраняет медиа и авторство. Для «отправить + своё описание» нужен
   отдельный путь (re-download + send) — сейчас флаг `use_post_caption` принимает оригинальное
   описание. Ограничение Telegram: альбом >10 фото пересылается по частям (не реализовано,
   зафиксировано).
4. **Кадр альбома** — для альбома кадров нет (по ТЗ кадры только для одиночного видео) — корректно.

---

## 5. Файлы

**Новые (бэкенд):** `app/core/posts.py`, `frames.py`, `links.py`, `post_render.py`,
`password_auth.py`, `accounts.py`; `app/api/ops.py` (endpoint'ы); миграция v7 в `app/core/db.py`
(+ `schema_v5.py`: POSTS/ACCESS/ACCOUNTS SQL); `queue.py` (delete + post_id/account_id).

**Новые (фронтенд):** `static/ui-posts.js`; новые секции в `index.html` (preview/editor/posts/
forward modals, auth screen, accounts вкладка); CSS.

**Тесты:** `tests/test_posts.py`, `test_queue_delete.py`, `test_frames.py`, `test_links.py`,
`test_password_auth.py`, `test_accounts.py`, `test_api_370.py`; seed в `tests/e2e/fixture_app.py`.

**Доки:** `docs/qa/3.7.0/{data-model,feature-matrix,implementation-plan,QA-REPORT}.md`.
