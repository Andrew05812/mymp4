# mymp4 3.7.0 — Feature Matrix

Матрица: функция → где в UI → backend endpoints → тесты → статус.

## Навигация и связи (направление #1)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Переход источник→посты | карточка источника (клик) | `GET /api/posts?source_id=` | `test_posts.py`, E2E B | ✅ |
| Переход пост→источник | карточка поста | навигация внутри app | `test_nav.py` | ✅ |
| Ссылка Telegram на сообщение | карточка поста/история | `tg://`/`t.me/.../<msg_id>` по chat+msg | `test_links.py` | ✅ (с fallback) |
| Пост→очередь (задание) | карточка поста | `queue.post_id` | `test_queue_delete.py` | ✅ |
| Событие→объект | история | `events.correlation`/`queue_task_id` | существующие | ✅ |

## Очередь (#2)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Удалить задание (failed/dead_letter/pending/cancelled) | кнопка «Удалить» в очереди | `POST /api/queue/{id}/delete` | `test_queue_delete.py` | ✅ |
| Массовое удаление (выбор) | bulk | `POST /api/queue/delete` | `test_queue_delete.py` | ✅ |
| Подтверждение + защита processing/sending | диалог + проверка статуса | серверная проверка | `test_queue_delete.py` | ✅ |
| История сохраняется | events не трогаются | — | `test_queue_delete.py` | ✅ |

## Посты/медиа (#3, #7, #9)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Единая модель поста (типы) | — | `posts.kind/media_type` | `test_posts.py` | ✅ |
| Capturing постов (NewMessage→posts) | — | `app.py on_new_message` + `posts.capture` | `test_posts.py` | ✅ |
| Dedup (повторное получение) | — | `UNIQUE(source, msg)` + `sent` | `test_posts.py` | ✅ |
| Предпросмотр поста по нажатию | модалка предпросмотра | `GET /api/posts/{id}` | `test_preview.py`, E2E B | ✅ |
| Меню действий поста | ⋯ в карточке | actions: open/desc/regen/delete/queue/source | `test_preview.py` | ✅ |
| Удалить пост (мягкое) | «Удалить» | `POST /api/posts/{id}/delete` | `test_posts.py` | ✅ |
| Поддержка типов контента | фильтр по типу | `posts.kind` + rules | `test_posts.py` | ✅ |

## Описание/предпросмотр (#5)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Редактор описания | модалка | `PUT /api/posts/{id}/caption` | `test_editor.py` | ✅ |
| Шаблоны/переменные | редактор | существующий `rules.caption_vars` | `test_editor.py` | ✅ |
| Предпросмотр = отправка (общий renderer) | редактор + карточка | `post_renderer` | `test_editor.py` | ✅ |
| Сброс к исходному | редактор | `caption_mode='keep'` | `test_editor.py` | ✅ |
| Проверка длины Telegram | редактор | валидация 4096 | `test_editor.py` | ✅ |

## Кадры видео (#4)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Авто-кадр одиночного видео | — | `frames.generate_frame` (FFmpeg) | `test_frames.py` | ✅ |
| Кнопка «Пересоздать кадр» | карточка/меню | `POST /api/posts/{id}/regenerate-frame` | `test_frames.py` | ✅ |
| Замена только после успеха | — | атомарная запись frame_path | `test_frames.py` | ✅ |
| Ошибка → старый кадр + понятная ошибка | — | try/except, fallback | `test_frames.py` | ✅ |
| Только одиночные видео (не альбомы) | — | проверка kind | `test_frames.py` | ✅ |

## Предыдущие посты (#8)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Список предыдущих постов | кнопка «Предыдущие посты» | `GET /api/posts?source_id=&kind=` | `test_preview.py` | ✅ |
| Поиск/фильтр/пагинация | список | `limit/offset/kind/q` | `test_preview.py` | ✅ |
| Выбор одного/нескольких | чекбоксы | — | E2E E | ✅ |
| Пересылка в тему + dedup | диалог | `POST /api/posts/forward` | `test_forward.py` | ✅ |

## Настройки по типу (#7)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Настройки уровня (источник/категория/глобал) | правила | существующая модель | существующие | ✅ |
| Фильтры по типу | фильтр списка | `posts.kind` | `test_preview.py` | ✅ |

## Авторизация (#10)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Запрос пароля у нового юзера | бот (mysw_bot) | `POST /api/auth/verify` | `test_auth.py` | ✅ |
| Хеш пароля (argon2) | — | `settings.auth.password_hash` | `test_auth.py` | ✅ |
| 7-дневный доступ | — | `access.expires_at` | `test_auth.py` | ✅ |
| Блокировки (10 ступеней) | — | `access_attempts` | `test_auth.py` | ✅ |
| Переживает перезапуск | — | БД-состояние | `test_auth.py` | ✅ |
| Удаление сообщения с паролем | бот | Bot API `deleteMessage` | `test_auth.py` | ⚠️ live-only |
| Защита API (WebApp + access) | — | `auth_dep` + access check | `test_auth.py` | ✅ |
| Кнопка Mini App только после auth | бот | по `access.expires_at` | `test_auth.py` | ✅ |

## Мультиаккаунт (#11)
| Функция | UI | Backend | Тесты | Статус |
|---|---|---|---|---|
| Сущность аккаунта | раздел «Аккаунты» | `accounts` | `test_accounts.py` | ✅ |
| Общий список источников | Источники + фильтр | `sources.account_id` | `test_accounts.py` | ✅ |
| Фильтр по аккаунту | select | `GET /api/sources?account_id=` | `test_accounts.py` | ✅ |
| Отключение/удаление аккаунта | аккаунты | `POST /api/accounts/{id}/...` | `test_accounts.py` | ✅ |
| Live-мульти-сессии (подключение 2-го) | — | Telethon multi-session | — | ⚠️ follow-up |

## Исправления P1 из 3.6.0 (#12)
| Проблема | Где | Тесты | Статус |
|---|---|---|---|
| P1-1 desktop grid | `ui-ui.css` | визуальный QA | ✅ |
| P1-3 bulk bar bottom-sheet | `ui-ui.css`/`index.html` | визуальный QA | ✅ |
| P2-1 delivery_unknown цвет | `ui-ops.js` tone | `test_*` | ✅ |
| P1-2 resend QA (fake-sink) | `fixture_app.py` | E2E D | ✅ |

## Статус (итог)
Реализовано: 1–8, 10, 12 полностью; 11 модель+UI+тесты. 
Follow-up (честно помечено): live-мульти-сессии (#11), live-удаление сообщений
с паролем (Bot API), live-тайминги альбомов.
