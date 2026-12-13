# 3.13.0 — Plan: Master Product Completion FR-01…FR-11

Дата начала: 13.12.2026. Baseline: **3.12.0 @ `17bb8609`** (local = GitHub `origin/main` = production mysw),
schema **v12**, 497 постов, service active, NRestarts=0, healthz ok, telegram_connected true.

Цель: довести все требования FR-01…FR-11 до реально работающего состояния (продукт, а не API),
сохранив поиск v12 и Range-стриминг без регрессий. Полное ТЗ — в мастер-документе владельца.

## 0. Итог кодового аудита (3 параллельных read-only аудита + точечные верификации)

| FR | Статус по коду | Суть |
|---|---|---|
| FR-01 ссылки | PARTIAL | честная генерация (links.py, тесты); мёртвы: очередь/история→пост (`post_id` не заполняется), item-альбома→сообщение, топик→настройки; `channel_link` нигде не вызывается |
| FR-02 очередь | PARTIAL | ядро полное (состояния, soft-delete, cancel, retry, recover, анти-дубли автопути); дефекты: timeout-дубль single-send, retry без status-guard, нет bulk-UI, «Открыть пост» мёртв |
| FR-03 альбомы | PARTIAL | целиком/атомарно/dedup — работает; >10 молча отбрасывается/обрезается, late-item race (`DELETE FROM post_items`) теряет элементы, нет `delivered_msg_id` альбома |
| FR-04 кадры | IMPLEMENTED | атомарно, safe-timestamp, 409-гарды; гэпы: thumb-кеш не инвалидируется, нет server-защиты параллельной регенерации |
| FR-05 подписи | PARTIAL | 5 режимов есть; **баг: тема-форма шлёт `none/original/template`** (сервер ждёт `keep/replace/prepend/append/remove` — шаблон топика молча игнорируется, подтверждено двумя аудитами); **маска-режим сломан** (client `{{TITLE}}` vs server `{source_title}`, `template` в PUT не передаётся → литеральные плейсхолдеры уходят в канал); 4096 не enforced в автопути; `CaptionIn` до 100К без серверной валидации |
| FR-06 preview | PARTIAL | в каждом отдельном пути preview==send (тесты); между путями расхождения: авто-send ≠ preview поста, `{date}/{time}` пустые/хардкод в topic-preview, `truncated` не показывается, `route-preview` без UI-потребителя, форматирование оригинала теряется в custom-отправке |
| FR-07 действия | PARTIAL | все 5 действий есть; soft-delete честно каталог-онли; гэпы: маска (см. FR-05), нет проверки активных queue items при удалении, confirm без объяснения, нет undo, глобальный каталог не обновляется после save |
| FR-08 топики | IMPLEMENTED | маршрутизация/типы/dedup/preview==send/legacy — работает; гэпы: тот же баг caption-лексикона, нет per-topic error-history/активности (данные есть в `queue.topic_id`/`delivered_dests`), keyword_mode без phrase/regex, route-preview без UI |
| FR-09 каталог | PARTIAL | каталог/поиск 3.12.0/фильтры/lazy/multi-select/forward без реимпорта — работает; **нет dedup повторной отправки** (forward_post не трогает sent-ledger, таблицы `forwarded` нет), **совместимость в UI не проверяется** (API умеет), нет персистентного состояния доставки |
| FR-10 пароль | IMPLEMENTED | лестница lockout ровно по ТЗ, Argon2id, SQLite-персист, owner вне lockout; **отклонение: кнопка Mini App всегда в /start** (по ТЗ — до авторизации кнопки нет), пароль из сообщений бота не обрабатывается (по ТЗ — вводится сообщением, удаляется best-effort) |
| FR-11 multi-account | PARTIAL | runtime реальна (независимые Telethon-клиенты, QR-2FA, изоляция, account-aware ДОСТАВКА); нет: per-account импорт (каталог primary-only), **account-aware media-resolver с fallback** (все media-пути — primary), переназначение задач при удалении аккаунта, `session_path` утекает в API |

## 1. Схема: v12 → v13 (только аддитивные изменения)

| Объект | Изменение | Зачем |
|---|---|---|
| `posts.caption_explicit INTEGER NOT NULL DEFAULT 0` | новая колонка | маркер «пользователь явно выставил подпись» — авто-отправка начинает использовать подпись поста (единый механизм, FR-05/FR-06) |
| `source_accounts(channel_id INTEGER, account_id INTEGER, first_seen REAL, PRIMARY KEY(channel_id, account_id))` | новая таблица | доступ к источнику через несколько reading-аккаунтов (FR-11.3/11.4); `sources.account_id` остаётся owner |
| `forwarded(id INTEGER PRIMARY KEY AUTOINCREMENT, dest_chat INTEGER NOT NULL, dest_topic INTEGER, source_id INTEGER NOT NULL, origin_msg_id INTEGER NOT NULL, mode TEXT, delivered_msg_id INTEGER, ts REAL NOT NULL, UNIQUE(dest_chat, dest_topic, source_id, origin_msg_id))` | новая таблица | dedup ручной отправки + история доставленных копий (FR-02/FR-09) |

Rollback: v13 — строгое надмножество v12 (колонка с DEFAULT + новые таблицы); код 3.12.0 работает
на схеме v13, игнорируя новые объекты. Полный restore — из WAL-safe бэкапа.

## 2. Темы работ и приоритеты

### P0 — целостность данных (дубли/потери в канале и каталоге)

- **T2.1** `processor._send_single`: амбивалентные ошибки (TimeoutError/срыв соединения — «Telegram мог принять»)
  → `delivery_unknown` вместо слепого `retry_wait` (зеркало альбомного пути D-357-2); `verify_and_retry`
  расширить на single (поиск доставленной копии в целевом чате по source/marker); тесты: timeout→unknown→
  verify→no-dup.
- **T2.2** `queue.retry/retry_many`: status-guard — сброс только из `pending/retry_wait/failed/dead_letter`;
  `sending/processing/delivery_unknown` → 409 с подсказкой (verify-first). API + UI. Тесты на гонку.
- **T2.6/T8.1** `forwarded`-ledger: `forward_post` читает ledger до отправки (повтор → честный ответ
  «уже отправлено <дата>», опционально force), пишет после подтверждения; `delivery_unknown` — не
  помечать (честно) + audit-строка. Дедуп для original- и custom-режимов. Тесты: повтор → 1 копия.
- **T1.2** Топик-форма: лексикон `caption_mode` = серверные 5 режимов (`keep/replace/prepend/append/remove`);
  серверная валидация `TopicIn.caption_mode` (pattern, как у `CaptionIn.mode`). Тест: шаблон топика
  реально применяется (preview==send).
- **T3.1** `capture_album`: merge вместо `DELETE FROM post_items` (INSERT OR IGNORE по `origin_msg_id`,
  порядок по msg-id, pos пересобирается) — late flush не теряет элементы; тест: flush(N) → late flush(1) →
  N+1 элементов.

### P1 — пробелы по явной спецификации

- **T4.1/T4.2 (FR-10)**: `/start` без grant → текст «Введите пароль», **без кнопки**; с grant → кнопка.
  Бот обрабатывает password-сообщения (только private chat, только ungranted user): `access.verify` →
  успех: grant + `deleteMessage` best-effort (честный warning при сбое) + launcher с кнопкой; провал:
  «Неверный пароль»/lockout-сообщение, счётчик тот же (атомарный, `@locked`), сообщение удаляется
  best-effort. Группы и granted-пользователи — игнор. Тесты: полный flow, lockout через сообщения,
  delete-failure, параллельные попытки.
- **T5.1 (FR-11)**: `POST /api/accounts/{id}/refresh` — диалоги клиента аккаунта N → merge в `sources`
  (dedup по `channel_id`, новый source → `account_id=N`, доступ → `source_accounts`); UI-кнопка
  «Импорт источников» на карточке аккаунта. Тесты: merge, dedup, per-account доступ.
- **T5.2 (FR-11)**: **account-aware media-resolver**: ordered candidates `[post.account_id] →
  source_accounts(origin_chat) → primary`; каждый через `account_manager.client_for` (проверка
  connected, пропуск paused/errored с записью причины); сообщение пере-резолвится через собственный
  клиент (`get_messages` → file reference данной сессии; **без передачи file_reference между сессиями**);
  первый успех побеждает; все провалились → честный 502 с причинами по аккаунтам. Точки: `/media`
  (photo-path + streaming), `/thumb`, frame-gen, `_forward_original` (source-аккаунт). PRIMARY-путь
  (account_id=1) — байт-в-байт как сейчас (регресс-тесты 3.12.0 обязательны). Тесты: fallback при
  недоступном primary, недоступный secondary, честная ошибка.
- **T5.4**: убрать `session_path` из ответов `/api/accounts*` (SELECT явный список колонок).
- **T2.3 (FR-01/FR-02)**: «Открыть пост» из очереди/истории: JOIN `queue(source_id,tg_msg_id) =
  posts(source_id,origin_msg_id)` в `/api/queue` и `/api/events` (работает и для существующих строк,
  без schema-изменений). UI без изменений (кнопка уже рендерится при наличии `post_id`).
- **T2.4 (FR-02)**: bulk-удаление в UI очереди (checkboxes + «Удалить выбранные» → существующий
  `POST /api/queue/delete`, safe/risky-семантика сохранена).
- **T1.1 (FR-05/FR-07)**: единый серверный рендер шаблона: новый `POST /api/caption/preview`
  `{post_id, mode, template, caption}` → `render_post_caption` (тот же объект, что preview/send);
  редактор: синтаксис переменных = серверный (один справочник из rules.py), live-preview = ответ
  сервера (клиентский `applyTemplate` убрать); PUT caption: явный `template` (пустая маска при replace
  → 400 «заполните шаблон или выберите другой режим»).
- **T1.3 (FR-05)**: серверная валидация длинны: `CaptionIn.caption` ≤ 4096 (400 с остатком), автопуть:
  `apply_caption`/pipeline truncate до 4096 **с флагом** + warning-лог; `truncated` показывается в
  редакторе и preview-модалке.
- **T1.5 (FR-05/FR-06)**: авто-путь использует подпись поста, если пользователь её явно выставил
  (`caption_explicit=1`): `processor` читает post-строку (по `source_id, origin_msg_id`) →
  `render_post_caption` вместо `rules.apply_caption(original)`. Дефолт (0) — поведение байт-в-байт как
  сейчас (регресс-тест). Единый механизм: preview поста = send авто = send custom.
- **T3.2 (FR-03)**: >10 элементов — честно: capture-кап 10 сохраняется (TG-группы ≤10, audit-событие
  при отбросе); `_forward_custom` с >10 медиа — chunked-отправка по ≤10 в порядке (логическая публикация
  одна), UI preview: предупреждение «альбом >10 будет отправлен в N частях».
- **T8.2 (FR-08/FR-09)**: forward-flow проверяет совместимость: `openForward` вызывает
  `POST /api/topics/route-preview` с `post_id` (реальный meta: duration/size) → список совместимых
  топиков с причинами; несостовимые — disabled + причина. Тема «Предпросмотр» в раздела Топиков —
  по реальному посту (выбор поста), не по синтетике.
- **T6.2 (FR-04)**: после регенерации инвалидировать `_thumbCache` (bust `?v=` / revoke blob) →
  карточка показывает новый кадр.
- **T9.2/T9.3/T9.4 (FR-01)**: per-item ссылки в preview альбома (`message_link` для `item.origin_msg_id`);
  топик в строках очереди (имя, клик → вкладка Топики); `channel_link` подключить в details/историю
  (публичные — ссылка, приватные — пояснение «приватный источник — ссылка недоступна» и в карточке
  источника).

### P2 — полировка

- **T1.4**: `{date}/{time}` в previews — реальные значения (route-preview — `post.ts`/`msg.date`;
  убрать хардкод «12.05.2026/10:30» в `/api/rules/preview` — параметр).
- **T3.3**: `delivered_msg_id` альбома (anchor id из multi-media response) → история со ссылкой.
- **T5.3 (FR-11)**: удаление аккаунта: активные queue-задачи → переназначить на аккаунт с доступом к
  источнику (есть в `source_accounts`) либо отменить с причиной; UI-подтверждение с последствиями.
- **T5.5**: UI — «доступен через» по источнику (список аккаунтов из `source_accounts`).
- **T6.3**: server-side guard параллельной ручной регенерации (in-flight set c TTL; 2-й POST → 409).
- **T7.1/T7.2 (FR-08)**: per-topic error-history (последние N ошибок из `queue` по `topic_id` + счётчики)
  и activity (delivered из `delivered_dests`/succeeded) — endpoint + карточка топика.
- **T7.3**: keyword_mode в форме топика — опции `phrase`/`regex` (rules.py поддерживает).
- **T8.3/T8.4**: история ручных отправок по посту (из `forwarded`: кому/когда/ссылка на delivered;
  `delivery_unknown` — с пояснением); audit-строки для unknown.
- **T10.2/T10.3 (FR-07)**: после save — обновление глобального каталога (фикс условия `state.sourceId`);
  confirm удаления с объяснением (+ проверка активных queue items: есть pending/processing/sending по
  посту → предложение «отменить задачи и удалить» (явно) или отказ с перечислением); `restore` endpoint
  (если реализуется undo-toast — иначе только explanation).
- **T2.5**: тексты confirm-диалогов (что удалится/сохранится).
- **T1.7 (опционально)**: сохранение entities оригинала в custom-отправке при `mode=keep` без template.

## 3. Порядок коммитов (логические, не смешивать проекты)

1. `docs(qa)`: plan.md + requirements-traceability.md (аудит-статусы).
2. `fix(queue)`: T2.1 + T2.2 + T2.3 (+ тесты).
3. `fix(albums)`: T3.1 + T3.2 + T3.3 (+ тесты).
4. `feat(forward)`: forwarded-ledger + dedup + history (T2.6/T8.1/T8.3/T8.4) (+ тесты).
5. `feat(caption)`: T1.1–T1.5 + T1.3 + T1.6 (preview endpoint, lexicon, 4096, explicit post caption,
   truncated UI) (+ тесты, вкл. регресс «авто-путь дефолт не меняется»).
6. `feat(auth)`: T4.1–T4.4 (bot password flow, button-gate) (+ тесты).
7. `feat(accounts)`: v13-миграция + T5.1–T5.5 (refresh, resolver, reassign, session_path, UI) (+ тесты).
8. `feat(ui)`: T2.4, T8.2, T6.2, T6.3, T7.1–T7.3, T9.2–T9.4, T10.2–T10.3, T2.5, T1.4 (+ frontend-тесты,
   visual QA, mobile viewports).
9. `test(e2e)`: расширение fixture-E2E (новые сценарии) + регресс (390–393, 3120 search/stream,
   media_playback) + новый production-browser E2E (когда дойдём до deploy).
10. `docs(qa)`: report.md, final traceability, deployment-report, backup-and-rollback, known-limitations.

## 4. Gate качества

- pytest (Windows) + Linux Docker exit 0 (полный набор, без skip без причины).
- frontend node-тесты (23+ новые).
- fixture browser E2E: все новые сценарии + регресс.
- **Регрессия 3.12.0 обязательна**: search (СКИДЫВАЕ/8837/«видео») и streaming (206/416/HEAD/TTFB/
  seek) — контрольный №58837 pos=2.
- Security-проход: auth-gate на новые эндпоинты, session_path/секреты не в ответах/логах,
  lockout-счётчик, allowlist-семантика не ослаблена.
- Deploy: WAL-safe бэкап + миграция v12→v13 на КОПИИ + deploy только mymp4 + prod smoke +
  production browser E2E + откат (документирован, v13 надмножество).

## 5. Владельцу после релиза

- Real Telegram multi-account acceptance (второй reading-аккаунт — сценарий 13.10 ТЗ) — нужен второй
  аккаунт владельца; до этого все локальные/integration-тесты будут покрыты.
- Android-приёмка 3.13.0 (сценарий в docs/qa/3.13.0/android-acceptance.md).
