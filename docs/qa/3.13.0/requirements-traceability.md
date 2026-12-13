# 3.13.0 — Requirements Traceability Matrix (FR-01…FR-11)

Статусы на момент код-аудита (13.12.2026, baseline 3.12.0 @17bb8609).
`Исходный` = статус по коду ДО изменений 3.13.0; `Цель 3.13.0` = целевой статус; `Фикс` = тема из plan.md;
`Статус` обновляется по мере выполнения (заполняется в финальном релизе).

Легенда: VERIFIED / PARTIAL / MISSING / BLOCKED / NOT_TESTED.

## FR-01 — Гиперссылки и навигация

| Пункт | Реализация (где) | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| публикация → исходное сообщение (публичный) | `links.message_link` → `t.me/<u>/<id>`; `GET /api/posts/{id}.link`; UI preview «Открыть оригинал» | VERIFIED (тесты test_links, e2e_392) | — | VERIFIED | — |
| публикация → исходное сообщение (приватный) | `t.me/c/<id>/<id>` + reason; честный fallback «приватный — только в приложении» | VERIFIED | пояснение на карточке источника (T9.4) | VERIFIED | — |
| источник → исходный Telegram-источник | карточка источника `data-open` (только при username) | PARTIAL (приватный — без объяснения) | T9.4 | VERIFIED | — |
| элемент альбома → его сообщение | НЕТ (origin_msg_id хранится per item, не рендерится) | MISSING | T9.2 | VERIFIED | — |
| очередь → исходный пост | механизм UI/API есть (`post_id`), но `post_id` никогда не заполняется (`app.py` enqueue) | PARTIAL (мёртв в prod) | T2.3 (JOIN queue→posts) | VERIFIED | — |
| история → пост | то же самое через `/api/events` join | PARTIAL | T2.3 | VERIFIED | — |
| топик → настройки | нет навигации; целевой топик в строках очереди не показывается | MISSING | T9.3 | VERIFIED | — |
| название канала в деталях/истории → источник | `links.channel_link` определён, НЕ вызывается; текст plain | PARTIAL | T9.4 | VERIFIED | — |
| пост → источник | кнопка «К источнику» (switch+scroll) | VERIFIED | — | VERIFIED | — |
| источник → посты | кнопка «Посты» (MutationObserver inject) | VERIFIED | — | VERIFIED | — |
| deep-link `#post-N` | `handleDeepLink` + auth-gate | VERIFIED (ui-logic.test) | — | VERIFIED | — |
| удалённое сообщение: проверка живости ссылки | нет (лимит: cheap-проверка невозможна) | MISSING (limitation) | задокументировать | LIMITATION | — |

## FR-02 — Полноценное управление очередью

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| состояния pending/processing/sending/succeeded/retry_wait/failed/delivery_unknown/dead_letter/cancelled | `queue.py` lifecycle | VERIFIED (test_queue) | — | VERIFIED | — |
| удаление failed/dead_letter (safe/risky, 409, force) | `queue.delete` soft-delete | VERIFIED (test_queue_delete) | T2.5 (тексты confirm) | VERIFIED | — |
| cancel pending/retry_wait | `queue.cancel` + UI | VERIFIED | — | VERIFIED | — |
| retry / retry_many / retry_all | есть, **без status-guard** (сбрасывает из любого статуса) | PARTIAL | T2.2 | VERIFIED | — |
| массовое удаление выбранных | API `POST /api/queue/delete` есть, UI — нет | PARTIAL | T2.4 | VERIFIED | — |
| причина ошибки + «технические детали» | `last_error` в UI | VERIFIED | — | VERIFIED | — |
| переход к исходному посту | мёртв (post_id NULL) | PARTIAL | T2.3 | VERIFIED | — |
| timeout-дубль single-send | `_send_single` except→retry_wait (слепой повтор) | PARTIAL (двойной risk) | T2.1 (delivery_unknown + verify) | VERIFIED | — |
| защита от дублей автопути | UNIQUE(source,msg)+idempotency+correlation+mark_sent | VERIFIED (test_3101) | — | VERIFIED | — |
| рестарт: processing→pending, sending→delivery_unknown | `queue.recover` | VERIFIED | — | VERIFIED | — |
| удаление ≠ удаление поста; история сохранена | soft-delete, events не трогает | VERIFIED (test) | — | VERIFIED | — |
| dedup ручного forward (повтор → не дублировать) | НЕТ (forward_post не трогает ledger) | MISSING | T2.6 (forwarded-ledger) | VERIFIED | — |

## FR-03 — Альбомы целиком

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| весь альбом в одном посте (order, общая подпись, media_group) | capture.py buffer + `capture_album` | VERIFIED (test_capture) | — | VERIFIED | — |
| идемпотентность повторной capture | INSERT OR IGNORE + anchor key | VERIFIED | T3.1 (merge, не замена) | VERIFIED | — |
| одна очередь-задача на группу (topics-режим) | correlation `topics-album:{src}:{grouped}` | VERIFIED (test_3101) | — | VERIFIED | — |
| атомарная отправка (SendMultiMedia), порядок | `send_file([media])` | VERIFIED (test_processor) | — | VERIFIED | — |
| частичная ошибка → delivery_unknown, без слепого повтора | `_send_album` D-357-2 | VERIFIED | — | VERIFIED | — |
| per-dest once (retry не дублирует) | `delivered_dests` | VERIFIED (test_topics_processor) | — | VERIFIED | — |
| >10 элементов | capture `del buf[10:]` (молча), custom forward `media[:10]` (молча) | PARTIAL (silent) | T3.2 (chunked + предупреждение) | VERIFIED | — |
| late-item race (элементы не теряются) | `DELETE FROM post_items` + insert (подмена) | PARTIAL (race-loss) | T3.1 (merge) | VERIFIED | — |
| delivered_msg_id альбома в истории | не сохраняется | MISSING | T3.3 | VERIFIED | — |
| legacy: фотоальбомы без видео не в очереди | историческое поведение | LIMITATION | задокументировать | LIMITATION | — |

## FR-04 — Случайный кадр + регенерация

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| авто-кадр одиночного видео без кадра (background на /media) | `frames.py` + `_schedule_frame_generation` | VERIFIED (test_frames, test_media_stream_20261211) | — | VERIFIED | — |
| safe-timestamp [0.08,0.92]·dur, probe, <2s→ошибка | `pick_sample_time` | VERIFIED | — | VERIFIED | — |
| атомарный publish (старый кадр жив при неудаче) | tempfile+os.replace, 502 | VERIFIED | — | VERIFIED | — |
| только одиночное видео (409 photo/doc/album) | `regen_frame` guard | VERIFIED (test) | — | VERIFIED | — |
| регенерация: один скачивание через LRU, ffmpeg | `regenerate_frame` | VERIFIED | — | VERIFIED | — |
| кнопка только для подходящих типов | UI `kind==='video'` + server 409 | VERIFIED | — | VERIFIED | — |
| обновлённый thumbnail без старого кеша | `_thumbCache` НЕ инвалидируется | PARTIAL | T6.2 | VERIFIED | — |
| защита от параллельной регенерации | только disable кнопки | PARTIAL | T6.3 (server 409) | VERIFIED | — |
| независимость от стриминга 3.12.0 | /media всегда байты, frame — отдельный путь | VERIFIED (test) | — | VERIFIED | — |

## FR-05 — Настройка описания/подписи

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| режимы keep/replace/prepend/append/remove | `rules.apply_caption` + `render_post_caption` | VERIFIED (test_rules, test_posts) | — | VERIFIED | — |
| per-post сохранение (caption/mode/template + caption_l для поиска) | `PUT /api/posts/{id}/caption` | VERIFIED | T1.1 (template передаётся, 400 на пустую маску) | VERIFIED | — |
| per-topic caption policy | `topics.policy` — **баг лексикона** (`none/original/template`) | PARTIAL (тихо игнорируется) | T1.2 (лексикон + валидация) | VERIFIED | — |
| маска/шаблон: единый синтаксис, live-preview = сервер | client `{{TITLE}}` vs server `{source_title}`; template в PUT не шлётся → плейсхолдеры уходят в канал | PARTIAL (сломано) | T1.1 (POST /api/caption/preview, убрать client-рендерер) | VERIFIED | — |
| 4096 без молчаливой обрезки | post-путь: truncate+flag, UI-счётчик; **авто-путь: без truncate**; `CaptionIn` до 100К | PARTIAL | T1.3 (серверная валидация + truncate в pipeline + UI флага) | VERIFIED | — |
| единый механизм preview=send | post-путь: да (тесты); **авто-путь ≠ preview поста** (original vs edited) | PARTIAL | T1.5 (caption_explicit: auto использует подпись поста) | VERIFIED | — |
| `{date}/{time}` реальные в previews | topic-preview: пустые; rules/preview: хардкод | PARTIAL | T1.4 | VERIFIED | — |
| `truncated` виден пользователю | не рендерится нигде | MISSING | T1.3/T1.6 (UI) | VERIFIED | — |
| персист: настройки сохраняются | posts/rules/topics columns | VERIFIED | — | VERIFIED | — |

## FR-06 — Точный предпросмотр публикации

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| preview всех элементов (медиа, порядок, подписи) | `GET /api/posts/{id}` (items + rendered_caption) + UI-модалка | VERIFIED (e2e_391) | — | VERIFIED | — |
| preview==send в post-пути | одна функция `render_post_caption` | VERIFIED (test) | — | VERIFIED | — |
| preview==send в topics-пути | `preview_caption` = `apply_caption` | VERIFIED (test) | T1.2 (чтобы policy работал) | VERIFIED | — |
| целевой чат/топик в preview | данные в `route-preview` (API), UI не использует | PARTIAL | T8.2 (forward-flow: совместимость+цель) | VERIFIED | — |
| предупреждения/несовместимость в UI | API возвращает compatible/reason; UI не вызывает | PARTIAL | T8.2 | VERIFIED | — |
| авто-send показывает то же, что preview | РАЗНЫЕ функции/исходники | PARTIAL | T1.5 | VERIFIED | — |
| форматирование оригинала в custom-отправке | plain text (entities теряются) | PARTIAL | T1.7 (опционально) | PARTIAL/LIMITATION | — |

## FR-07 — Полноценные действия для каждой публикации

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| редактирование описания (редактор, save, обновление карточки) | `openEditor` + PUT | PARTIAL (маска сломана; глоб. каталог не обновляется) | T1.1, T10.2 | VERIFIED | — |
| регенерация кадра (только подходящие) | меню + 409 | VERIFIED | T6.2/T6.3 (UX) | VERIFIED | — |
| удаление поста: только каталог (TG msg/копии/история не трогаются) | `soft_delete` | VERIFIED (test) | T10.3 (объяснение confirm) | VERIFIED | — |
| проверка активных queue items перед удалением | НЕТ (pending задача доставит «удалённый» пост) | MISSING | T10.3 (guard + явная отмена задач) | VERIFIED | — |
| undo/restore | `restore()` в store, HTTP-эндпоинта НЕТ | MISSING | T10.3 (решение при имплементации) | VERIFIED/LIMITATION | — |
| открытие/предпросмотр | menu + click + deep-link | VERIFIED | — | VERIFIED | — |
| реальный результат (без оптимистичного success) | все действия → фактический ответ API | VERIFIED | — | VERIFIED | — |

## FR-08 — Топики, типы контента, фильтры

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| CRUD топиков (название, chat, forum id, enabled, приоритет, scope, 7 типов, duration/size/res, keywords, caption) | topics.py + API + UI | VERIFIED (test_topics 22, e2e_393) | T1.2, T7.3 | VERIFIED | — |
| маршрутизация (priority, dedup dest, причины) | `route_topics` | VERIFIED | — | VERIFIED | — |
| альбом = единица маршрутизации, целиком в каждый dest | `topics-album` correlation | VERIFIED | — | VERIFIED | — |
| per-dest caption policy, preview==send | `preview_caption` | PARTIAL (баг лексикона) | T1.2 | VERIFIED | — |
| legacy-режим дефолт, исторический путь не изменён | routing_mode 'legacy' | VERIFIED (test) | — | VERIFIED | — |
| изоляция настроек топиков | per-row columns | VERIFIED | — | VERIFIED | — |
| история ошибок топика | нет (данные в queue.topic_id есть) | MISSING | T7.1 | VERIFIED | — |
| активность/статус-метрики топика | нет (delivered_dests есть) | MISSING | T7.2 | VERIFIED | — |
| совместимость при выборе в forward-flow | API умеет, UI не вызывает | PARTIAL | T8.2 | VERIFIED | — |
| удаление/выключение топика с активными задачами | snapshot держится, история сохраняется; явной проверки нет | PARTIAL | задокументировать (+T10.3-паттерн если дёшево) | VERIFIED/LIMITATION | — |

## FR-09 — Глобальный каталог и предыдущие публикации

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| точка входа «Предыдущие посты» (отдельный UI-раздел) | вкладка Посты → `loadAllPosts` | VERIFIED (e2e_390) | — | VERIFIED | — |
| поиск = движок 3.12.0 (частичные, кириллица, ранж, 1–2 символа) | общий `_where_posts` | VERIFIED (test_search_3120 ~25) | — (регресс обязателен) | VERIFIED | — |
| фильтры (источник/тип), count==page | SQL-фильтры | VERIFIED | T8.x опц.: диапазон дат | VERIFIED | — |
| pagination/lazy, без BLOB в списке | LIMIT/OFFSET, /thumb для карточек | VERIFIED | — | VERIFIED | — |
| preview + multi-select | модалка + checkboxes | VERIFIED | — | VERIFIED | — |
| выбор топика + проверка совместимости | **UI не проверяет** (API умеет) | PARTIAL | T8.2 | VERIFIED | — |
| отправка без повторного импорта | forward_post (немедленный, использует сохранённый origin) | VERIFIED (test_3101) | — | VERIFIED | — |
| защита от повторного добавления (dedup) | **НЕТ** (ledger не читается/не пишется) | MISSING | T2.6 | VERIFIED | — |
| состояние доставки (персистентно) | только ответ вызова + audit при успехе | PARTIAL | T8.3 (forwarded-ledger → история) | VERIFIED | — |
| delivery_unknown честно, без автоповтора | `_delivery_error_kind` | VERIFIED (test_3101) | T8.4 (audit-строка) | VERIFIED | — |

## FR-10 — Доступ по паролю

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| Argon2id, пароль не в открытом виде/URL/логах | `password_auth.py` | VERIFIED (test_password_auth) | — | VERIFIED | — |
| grant 7 дней, /start восстанавливает | `ACCESS_DAYS`, launcher | VERIFIED | — | VERIFIED | — |
| кнопка Mini App НЕ до авторизации | **кнопка ВСЕГДА в /start** | PARTIAL (отклонение от ТЗ) | T4.1 | VERIFIED | — |
| пароль вводится сообщением боту, удаление best-effort | бот сообщения-пароли НЕ обрабатывает (только экран Mini App) | MISSING (отклонение) | T4.2 | VERIFIED | — |
| 5 попыток → лестница 60с…7дн (10 ступеней), дальше стабильно | `LOCKOUT_SEQUENCE`, эскалация по 5 | VERIFIED (clock-injected тесты) | — | VERIFIED | — |
| атомарность/персист/без сброса на /start-рестарт | SQLite `access_attempts`, `@locked` | VERIFIED | T4.4 (тест параллельных) | VERIFIED | — |
| owner вне lockout (set-password identity-gated) | есть | VERIFIED | — | VERIFIED | — |
| backend-gate на всех data-эндпоинтах; подмена frontend не работает | `auth_dep` 75+ маршрутов | VERIFIED | (новые эндпоинты — тот же gate) | VERIFIED | — |
| поле пароля чистится (и при неудаче) | только при успехе | PARTIAL | T4.3 | VERIFIED | — |
| /api/auth/status: is_owner/allowed для валидного initData | есть (своя запись, не enumeration) | LIMITATION | задокументировать | LIMITATION | — |

## FR-11 — Многоаккаунтность reading-аккаунтов

| Пункт | Реализация | Исходный | Фикс | Цель | Статус |
|---|---|---|---|---|---|
| разделение app user / reading account | архитектурно да (Bot API vs Telethon sessions) | VERIFIED | — | VERIFIED | — |
| независимые Telethon-клиенты, QR-2FA, пауза/статусы | `AccountManager` | VERIFIED (test_account_manager) | — | VERIFIED | — |
| primary = production @ad4mp4 сохраняется | `set_primary_client` app.py:408 | VERIFIED | — | VERIFIED | — |
| add/disable/enable/remove аккаунтов (primary защищён, reassign sources) | `AccountStore` + API + UI | VERIFIED (test_accounts) | T5.3 (tasks при remove) | VERIFIED | — |
| account-aware ДОСТАВКА | `client_for(task.account_id)` | VERIFIED | — | VERIFIED | — |
| per-account импорт источников (единый каталог) | refresh_sources — **primary-only** | MISSING | T5.1 | VERIFIED | — |
| дедупликация источника по peer id; per-source список аккаунтов | `sources.channel_id` PK; per-accounts — нет | PARTIAL | T5.1 (source_accounts) | VERIFIED | — |
| no duplicate posts через несколько аккаунтов | UNIQUE(source,origin_msg) | VERIFIED | (регресс) | VERIFIED | — |
| account-aware media-resolver + fallback | **все media-пути primary-only** | MISSING | T5.2 | VERIFIED | — |
| без передачи file_reference между сессиями (перерезолвинг) | сейчас тривиально (один клиент) | — | T5.2 (дизайн: get_messages через свой клиент) | VERIFIED | — |
| удаление аккаунта не уничтожает каталог/публикации/историю | sources reassign; **queue-задачи фанятся** | PARTIAL | T5.3 | VERIFIED | — |
| `session_path` не в API | **утекает** (`SELECT *`) | PARTIAL (security) | T5.4 | VERIFIED | — |
| all app users — общий каталог | `/api/state` общий | VERIFIED (test_372_multiuser) | (регресс) | VERIFIED | — |
| real TG two-account acceptance | — | BLOCKED (нужен второй аккаунт владельца) | сценарий в android/real-acceptance | BLOCKED_OWNER | — |

## Сквозные (release gate §22)

- поиск v12 и Range-стриминг: ОБЯЗАТЕЛЬНАЯ регрессия после каждого коммита, затронувшего posts/media (e2e_3120, №58837).
- security: новые эндпоинты под `auth_dep`; session_path/секреты вне ответов и логов; lockout не ослаблен.
- миграция v13: только аддитивная; проверка на копии prod-бэкапа; rollback = 3.12.0-код поверх v13 (надмножество) или restore.
