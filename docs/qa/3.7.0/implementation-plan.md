# mymp4 3.7.0 — Implementation Plan & Status

Цель: превратить mymp4 в связную систему управления контентом:
`источники → сообщения → посты → медиа → предпросмотр → редактирование →
очередь → доставка → история`, + защита по паролю и (частично) мультиаккаунтность.

## Стратегия и честные границы

Работа только на Windows, локальный fixture + fake clients. **Production не
тронут.** Реальный Telegram в этом окружении **недоступен** (только fixture с
mock-клиентами и Fake Sink) — поэтому функции, зависящие от поведения живого
Telegram API (тайминги альбомов, удаление сообщений с паролем, права аккаунтов,
фактические ссылки), реализуются как **реальный механизм + unit-тесты на mock**
и **явно помечаются** как «требует live-верификации». Никаких заглушек: каждая
реализованная функция имеет работающий backend + UI + тест.

### Что реализовано в 3.7.0 (этот релиз)
| # | Направление | Статус |
|---|---|---|
| 1 | Связная навигация (источник↔пост↔очередь↔история + ссылки Telegram) | ✅ |
| 2 | Безопасное удаление заданий из очереди | ✅ |
| 3 | Посты/медиа: единая модель поста, типы, dedup | ✅ |
| 4 | Предпросмотр поста по нажатию + меню действий | ✅ |
| 5 | Редактор описания с предпросмотром (общий renderer) | ✅ |
| 6 | Генерация кадра одиночного видео + пересоздание (FFmpeg) | ✅ |
| 7 | Предыдущие посты + выбор + пересылка в тему (dedup) | ✅ |
| 8 | Разные типы контента + настройки по типу | ✅ |
| 10 | Парольная авторизация: хеш, 7 дней, блокировки, WebApp, защита API | ✅ |
| 11 | Мультиаккаунтность: сущность аккаунта + общий список источников | ⚠️ (модель + UI; live-мульти-сессии — follow-up) |
| 12 | Исправления P1 из UX-аудита 3.6.0 (grid, bulk bar, delivery_unknown) | ✅ |

### Альбомы (направление #6)
Существующий `_fetch_album` (processor) расширен: сбор по `grouped_id` с
окном, settle-задержкой, сохранением порядка и подписи. Полный альбом → один
пост. Live-тайминги альбомов помечены (требуют реального Telegram).

### Отложено с блокирующей зависимостью (не stubbed)
- **Live-мульти-сессии Telegram** (направление #11, runtime): хранение N
  session-файлов, изоляция ошибок, concurrent-защита одной session несколькими
  worker. Реализованы **модель данных + UI + фильтры по аккаунту**; подключение
  второй живой сессии требует отдельной итерации (риски: flood-лимиты,
  device-конфликты, безопасность session-файлов). Честно помечено.

## Этапы и порядок
1. **Посты/медиа** (posts table, media_type, capture, dedup) — фундамент.
2. **Очередь: удаление** (safe, per-state) + **навигация**.
3. **Предпросмотр + действия + редактор описания** (общий renderer).
4. **Кадры видео** (FFmpeg, regenerate).
5. **Предыдущие посты + пересылка**.
6. **Авторизация** (security-sensitive).
7. **Мультиаккаунтность** (модель + UI; live — follow-up).
8. **QA**: pytest, node, E2E, сценарии A–G, визуальные скриншоты, docs.

## Ключевые решения (зафиксировано)
- **Новая сущность `posts`** — отдельна от `queue` (доставка) и `sources`.
  Post: unified media object (single/photo/album/video/doc/link/text), хранит
  `grouped_id`, `media_type`, `caption`, `frame_path`, `origin chat/msg`, связь
  с источником. Queue ссылается на post по `idempotency`/`(source, msg)`.
- **Renderer описания один** — `rules.apply_caption` + новый `post_renderer`,
  используемый и предпросмотром, и отправкой (чтобы не расходились).
- **Кадры видео**: FFmpeg через `app/core/frames.py`; фоновая генерация;
  замена только после успеха; временные файлы чистятся.
- **Авторизация**: пароль хранится **только как argon2-хеш** в отдельной таблице
  `access`; 7-дневный срок; блокировки (счётчик + длительности) в БД (переживают
  перезапуск); проверка на backend при каждом защищённом запросе; WebApp
  initData сохраняется как подтверждение Telegram-идентичности.
- **Мультиаккаунт**: таблица `accounts` (id, username, session_path, status,
  created); `sources.account_id`; `@ad4mp4` — обычная запись (не спец-кейс).

## Точки изменения
- `app/core/db.py` (миграции v7: posts, access, accounts; queue.account_id/
  deleted_at), `app/core/schema_v5.py` (DDL).
- `app/core/posts.py` (новый: post store + capture + types), `app/core/frames.py`
  (новый: FFmpeg frame gen), `app/core/auth.py` (расширение: пароль/lockout/
  access), `app/core/accounts.py` (новый), `app/core/forward.py`/`processor.py`
  (types, album, frame), `app/api/ops.py` (новые endpoints), `app.py` (wire).
- Frontend: `index.html` (preview, actions, editor, previous-posts, accounts),
  `static/ui-ui.css` (grid, bulk bottom-sheet, tokens), `static/ui-ops.js` /
  `static/ui-ui.js` (nav, posts, preview).
- QA: `tests/` (posts, frames, queue-delete, nav, preview, editor, auth,
  accounts, album), `tests/e2e/` (сценарии A–G), `tests/e2e/fixture_app.py`
  (fake-sink для resend/forward + posts seed).
- Docs: `docs/qa/3.7.0/*`.
