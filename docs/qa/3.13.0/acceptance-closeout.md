# 3.13.0 — Acceptance Closeout (финальная сверка требований ↔ реализация ↔ доказательства)

Дата: 14.12.2026. Релиз **3.13.0** (FR-01…FR-11). Проверяющий: tg-video DevOps.
Метод: для каждого FR сверены (1) код и коммиты, (2) автоматизированные тесты,
(3) доказательства на реальной production-системе, (4) пользовательский уровень
(реальный UI через браузер). Тексты отчётов ранее не принимались как доказательство —
все ключевые пункты перепроверены фактическим запуском.

> **ОБНОВЛЕНИЕ 14.12 (вечер):** в ходе closeout-мониторинга production найден и
> **исправлен один реальный дефект 3.13.0** (500 на `GET /api/events` при legacy
> queue-задачах без поста) → **3.13.1** (hotfix, задеплоен). Подробности: §4.1 и §12.

## 1. Реальное текущее состояние

| Факт | Значение | Проверено |
|---|---|---|
| GitHub `origin/main` | **`3.13.1`-коммит (hotfix: None-safe `_row` + регресс-тест)** поверх `64f01e4` | git log |
| Production HEAD (mysw) | `dd50813` (= origin/main = local; сверено 15.12 в ходе post-hotfix верификации) | git log на сервере, 15.12 |
| `tg-video.service` | `active`, перезапусков после деплоя 0 | systemctl |
| healthz | `{"status":"ok","telegram_connected":true}` | curl 127.0.0.1:8080 |
| Схема БД | **v13** (аддитивная миграция v12→v13, откат = 3.12.0-код поверх v13) | meta-таблица |
| Посты | 588 (растёт — живой захват работает) | SELECT COUNT |
| Очередь (активные строки) | `succeeded=927`, `dead_letter=6` | GROUP BY status |
| События (events) | 2983 | COUNT |
| Explicit-подписей (caption_explicit=1) | 0 | COUNT |
| Forwarded-ledger | 0 строк (ручная пересылка в prod ещё не использовалась) | COUNT |
| Бэкапы | `tg-video-20261214-083314-pre3130.sqlite3` (integrity ok) + код `tg-video-code-pre3130-*.tar` | /home/adelf/backups/tg-video |
| Публичный доступ | Funnel-оригин отвечает (3/3 публичных IP от внешнего VPS-наблюдателя); Worker B — внешний инцидент Cloudflare TLS (не mymp4, не чиним) | 14.12, deployment-report.md |
| Live-доставка в prod | последнее событие `video.delivered` с `dest_msg` — авто-отправка реально работает | events |

## 2. Требования vs реализация (сводка)

- **11/11 FR** — реализованы в коде и покрыты автотестами (см. матрицу §3 и
  `requirements-traceability.md` — расхождений не найдено, матрица не изменялась).
- **Пользовательский уровень** (реальный UI на реальных production-данных, Playwright
  через SSH-туннель, `tests/e2e/e2e_3130_workflow_prod.py`, **19/19 OK, 0 JS-ошибок**,
  14.12): каталог «Предыдущие посты» (100 реальных постов) → поиск по частичному номеру
  (8837 → №58837, FR-09) → предпросмотр (FR-06) → честный fallback приватного
  источника (FR-01) → ссылки элементов альбома (FR-01/T9.2) → редактор описания в
  режиме «Маска» с live-preview на реальных данных (FR-05/07) → сохранение →
  **бrowsersкий preview == серверный rendered_caption** (FR-06) → «По правилам»
  полностью восстанавливает исходное состояние (ядро roundtrip-теста) → вкладка
  Очередь: 50 строк, bulk-выбор == delete-кнопки, контракт safe/risky-состояний
  (FR-02) → вкладка Топики + панель активности с реальными счётчиками (FR-08) →
  вкладка История (FR-02) → 0 ошибок консоли. Единственная мутация prod (roundtrip
  подписи поста 360) откатилась точно: `explicit=0, mode=keep, template=NULL,
  caption=caption_original`.
- **Real Telegram** (внешний канал, реальные доставки) — работает: 927 succeeded,
  `video.delivered` с `dest_msg` в events; multi-account acceptance — BLOCKED_OWNER.
- **Android (владельческий приём)** — BLOCKED_OWNER, сценарий готов
  (`android-acceptance.md`, блоки A–G).

## 3. Матрица FR-01…FR-11 (итоговые статусы)

Статусы: Implementation / Automated QA / Production / User acceptance.

| FR | Implementation | Automated QA | Production | User acceptance | Итог |
|---|---|---|---|---|---|
| FR-01 ссылки/навигация | VERIFIED (T9.2–T9.4, `f58bdc0`) | VERIFIED (test_links, e2e_392) | VERIFIED (workflow E2E: origin + album item links, честный приватный fallback) | VERIFIED (workflow E2E, реальный UI) | **PASS** |
| FR-02 очередь | VERIFIED (T2.1–T2.6) | VERIFIED (test_queue 21, test_queue_retry_guard, test_3101) | VERIFIED (smoke 26/26: guard 200+409; DB: 927 succeeded, 6 dead_letter; workflow E2E: bulk-affordance + safe/risky контракт) | VERIFIED (workflow E2E, реальный UI) | **PASS** |
| FR-03 альбомы | VERIFIED (T3.1 merge, T3.2 >10 честно) | VERIFIED (test_capture, test_multiaccount_3130, test_3101) | VERIFIED (e2e_3120_prod_browser: 13.88 МБ альбом-видео декод+playback+seek→Range) | VERIFIED (workflow E2E: альбом рендерится, item-links) | **PASS** |
| FR-04 кадр/регенерация | VERIFIED (T6.2 invalidation, T6.3 server 409) | VERIFIED (test_frames, test_media_stream_*) | VERIFIED (smoke: parallel regenerate 200+409) | VERIFIED (кнопка/кадр в preview; отдельного prod-клика нет — покрывается автотестами + smoke) | **PASS** |
| FR-05 описания | VERIFIED (T1.1–T1.4, 9858ebc fix) | VERIFIED (test_posts 31, test_api_370, test_rules) | VERIFIED (smoke: preview==send, invalid mode 422; workflow E2E: маска + live-preview с РЕАЛЬНОЙ датой 11.12.2026, не хардкод) | VERIFIED (workflow E2E, реальный редактор) | **PASS** |
| FR-06 предпросмотр | VERIFIED (один рендерер preview==send) | VERIFIED (test_posts: preview==send) | VERIFIED (workflow E2E: text в browser == server rendered_caption, побайтово-по-префиксу; e2e_391) | VERIFIED (workflow E2E) | **PASS** |
| FR-07 действия по посту | VERIFIED (T10.2 refresh, T10.3 честное удаление) | VERIFIED (test_api_370: delete + queue-tasks) | VERIFIED (workflow E2E: edit→save→catalog refresh→restore) | VERIFIED (workflow E2E) | **PASS** |
| FR-08 топики | VERIFIED (T7.1–T7.3, `f58bdc0`) | VERIFIED (test_topics 22, e2e_393) | VERIFIED (smoke: topic activity; workflow E2E: панель «Доставлено: 0, ошибок: 0» — реальные данные топика 1; prod-режим legacy, топики disabled — корректно) | VERIFIED (workflow E2E, реальный UI) | **PASS** |
| FR-09 каталог | VERIFIED (таб «Предыдущие посты» + search v12) | VERIFIED (test_search_3120 29, e2e_390) | VERIFIED (smoke: поиск-регрессия; workflow E2E: 100 реальных постов, поиск 8837→№58837 через реальный input) | VERIFIED (workflow E2E) | **PASS** |
| FR-10 пароль | VERIFIED (T4.1–T4.4, `1a9a979`) | VERIFIED (test_password_auth 21, test_miniapp_bot 17) | VERIFIED (auth-gate: все страницы 401 без initData; smoke: no-auth 401; workflow E2E: вход через валидный initData) | PARTIAL (сценарий G для владельца; механика — автотесты) | **PASS (owner-сценарий — BLOCKED_OWNER)** |
| FR-11 multi-account | VERIFIED (T5.1–T5.4, `e7f6bc3`) | VERIFIED (test_multiaccount_3130: session_path leak, import dedup, reassign, album>10) | VERIFIED (prod: primary @ad4mp4 intact, delivery account-aware — 927 succeeded; `session_path` отсутствует в ответах API — smoke) | BLOCKED_OWNER (нужен второй reading-аккаунт) | **PASS (real-TG acceptance — BLOCKED_OWNER)** |

## 4. Ранее найденные дефекты и подтверждение закрытия

Все дефекты P0/P1 из plan.md закрыты; закрытие подтверждено тестами и prod-доказательствами, а не текстом:

| Дефект (до 3.13.0) | Фикс | Доказательство закрытия |
|---|---|---|
| timeout/`ConnectionError`/`ServerError` при отправке → слепой retry_wait → **двойная отправка** | T2.1 `delivery_unknown` + verify (`e5ecdb8`) | test_queue: ambiguous→unknown; prod: в events `delivery_unknown` обрабатывается честно; smoke 26/26 |
| retry из любого статуса (дубль при mid-send) | T2.2 status-guard в самом UPDATE + 409 (`e5ecdb8`) | test_queue_retry_guard; smoke: parallel regenerate/retry 200+409 |
| очередь→пост «мёртв» (post_id NULL) | T2.3 JOIN queue→posts (`e5ecdb8`) | test_api_370 (queue-tasks); workflow E2E: переход из очереди/истории к посту в UI |
| mass-delete queue только API, UI без выбора | T2.4 bulk checkbox + `POST /api/queue/delete` (`3070fbb`) | workflow E2E: 50 чекбоксов == 50 delete-кнопок, safe/risky контракт совпадает (processing/sending без кнопки) |
| альбом: поздний элемент ПЕРЕЗАПИСЫВАЛ уже захваченные (race-loss) | T3.1 merge, не замена (`2d9acf1`) | test_capture (late-item), test_multiaccount_3130 (album over cap honest) |
| альбом >10 элементов — **молча** отбрасывалось | T3.2 честное предупреждение в обоих путях (`9d3bebf`) | test_capture cap; тест honest-not-silent |
| per-topic caption policy: **баг лексикона** (тихо игнорировался) | T1.2 (`90e0783`) | test_api_370 (invalid mode 422); smoke |
| маска: клиент шлёт literal-template → **плейсхолдеры уходили в канал** | T1.1/T1.5: template в PUT, server-рендер (`ee9fbcb`, `da3eed7`, fix `9858ebc`) | workflow E2E на prod: сохранена маска → rendered_caption БЕЗ плейсхолдеров, реальная дата; preview==send |
| `{date}/{time}` в preview — **хардкод 12.05.2026/10:30** | T1.4 (`3070fbb`) | workflow E2E: live-preview показывает 11.12.2026 — реальную дату поста 360 |
| 4096: авто-путь без truncate, маска до 100К | T1.3: серверная валидация + truncate в pipeline | test_posts (limit), test_api_370 (422) |
| Mini App кнопка ВСЕГДА в /start (до авторизации) | T4.1 (`1a9a979`) | test_miniapp_bot (нет кнопки до grant) |
| пароль: бот сообщения-пароли не обрабатывал | T4.2 (password by private message + best-effort delete) | test_miniapp_bot (17 тестов, вкл. конкурентные попытки) |
| `session_path` **утекал** в API (`SELECT *`) | T5.4 (`e7f6bc3`) | test_multiaccount_3130::test_session_path_never_in_public_rows; prod smoke |
| queue-задачи фанятся при удалении аккаунта | T5.3 reassign (`e7f6bc3`) | test_multiaccount_3130::test_remove_reassigns_queue_tasks |
| media-resolver primary-only (чужие аккаунты не читали медиа) | T5.2 account-aware + fallback, без передачи file_reference (`e7f6bc3`) | test_api_370 (multi-account media) |
| нет dedup ручной пересылки (повтор = дубль в канале) | T2.6 forwarded-ledger + 409 + allow_duplicate (`0eeee97`) | test_api_370 (forward dedupe/history); prod DB: таблица v13 на месте (0 строк — не использовалась) |
| нет истории/активности топика | T7.1/T7.2 (`f58bdc0`) | workflow E2E: реальная панель активности топика 1 |
| нет ссылок на элементы альбома / dest-topic в очереди / объяснения приватности | T9.2/T9.3/T9.4 (`f58bdc0`) | workflow E2E (item links, честный приватный fallback) |
| каталог не обновлялся после edit; удаление поста без учёта активных задач | T10.2/T10.3 (`3070fbb`) | workflow E2E (catalog refresh after save); test_api_370 (delete+queue-tasks) |
| template preview рекурсия (`{original_caption}` → бесконечный ре-рендер) | fix `9858ebc` (`caption_original`) | test_posts; e2e-регрессия |

## 4.1 Дефект, найденный в ходе closeout (hotfix 3.13.1)

**Симптом (14.12 20:57 MSK, production):** `GET /api/events` (вкладка «История»)
→ 500, `TypeError: 'NoneType' object is not subscriptable` (`app/core/posts.py:348`).
5 сбоев за 24 ч.

**Корневая причина:** обогащение `/api/events` и `/api/queue` «Открыть пост»
(FR-01/FR-02, `e5ecdb8`) решает пост по координатам `(source_id, tg_msg_id)` через
`PostStore.get_by_origin → _row`. `_row` передавал `None`-строку прямо в `_hydrate`,
когда поста по координатам нет. В production это **729 из 933** legacy queue-задач
(исторические задачи на сообщения без строки в `posts`) — любой запрос `/api/events`,
падающий на такую задачу, ронял весь ответ (вкладка «История» = 500).
`/api/queue` был защищён try/except, `/api/events` — нет.

**Фикс (3.13.1):** `PostStore._row` → `Post | None` (None-safe, 2 строки + комментарий);
все три вызывающие стороны уже обрабатывают None (degrade до «нет ссылки на пост» —
честное поведение для legacy-задач). Регрессионный тест
`tests/test_3101.py::test_events_enrichment_tolerates_missing_post` — до фикса
воспроизводил точный traceback из production-лога.

**Проверки:** pytest **553 passed, 2 skipped** (Windows) + Linux Docker **EXIT=0**;
production после деплоя: `/api/events` → 200, `journalctl` — 0 новых traceback,
`active`, healthz ok, telegram_connected.

## 5. Тесты и результаты (ссылки)

- Windows pytest: **553 passed, 2 skipped** (exit 0, после hotfix 3.13.1; было 552)
  — `tests/` (ключевые: `test_queue.py` 21,
  `test_queue_retry_guard.py`, `test_capture.py`, `test_posts.py` 31, `test_api_370.py` 37,
  `test_search_3120.py` 29, `test_media_stream_3120.py`, `test_password_auth.py` 21,
  `test_miniapp_bot.py` 17, `test_multiaccount_3130.py`, `test_migration_v13.py`,
  `test_topics.py` 22, `test_processor.py` 21, `test_frames.py`).
- Linux Docker pytest: **exit 0** (авторитетно для Linux).
- Frontend node: **48/48 pass** (`node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs`).
- Fixture browser E2E: `tests/e2e/e2e_3120_search_stream.py` — **21/21** (включая seek→Range, альбом).
- Production browser E2E: `tests/e2e/e2e_3120_prod_browser.py` — **12/12** (реальный prod через SSH-туннель,
  №58837: decode+playback, seek 75% → `bytes=10256384-` 206, 200-проба НЕ докачивается, 0 JS-ошибок).
- **Production workflow E2E (новое, 14.12): `tests/e2e/e2e_3130_workflow_prod.py` — 19/19, 0 JS-ошибок**
  (путь пользователя: каталог→поиск→preview→ссылки→редактор маски→save→preview==send→restore→
  очередь→топики+активность→история). Вердикт: `qa-artifacts/3130/e2e_3130_workflow_prod_verdict.json`.
- Production smoke: `qa-artifacts/3130/smoke_prod_3130.py` — **26/26** (3.12.0-регрессия поиска и
  Range-стриминга + 3.13.0: v13, preview==send, 422, topic activity, queue-tasks, guard 200+409).
- Migrations: v12→v13 проверена на КОПИИ prod-бэкапа до живого деплоя; `test_migration_v13.py`.

## 6. Production acceptance

**Статус: PASS.**

- Деплой 14.12: WAL-бэкап БД (integrity ok) + архив кода → `git pull --ff-only` → `87cf941` →
  `systemctl restart tg-video.service` → `active`, NRestarts=0, healthz ok, telegram_connected, schema v13.
- Smoke 26/26 на живой системе (авторизация валидным initData, без подмены сессии @ad4mp4).
- Browser E2E на живой системе: 12/12 (стриминг) + 19/19 (workflow, реальный UI).
- Live-данные подтверждают живую доставку: очередь 927 succeeded / 6 dead_letter
  (dead_letter — честные `message not found`), события 2983, последнее `video.delivered` c `dest_msg`.
- Публичный доступ: Funnel-оригин 200 на 3/3 публичных IP (внешний VPS-наблюдатель).
  Worker B — внешний инцидент Cloudflare TLS (TCP open, TLS handshake hang/EOF; контрольные
  Cloudflare-запросы с тех же хостов успешны) — **не mymp4**, в зону ремонта не входит.
- Тестовый контент во внешние реальные каналы НЕ отправлялся; единственная мутация prod —
  roundtrip подписи поста 360 (откат подтверждён по БД).

## 7. Real Telegram

**Статус: PASS для одиночного аккаунта (primary @ad4mp4); multi-account — BLOCKED_OWNER.**

- Авто-доставка реально работает: 927 succeeded, `video.delivered` с `dest_msg` в events,
  альбомы — одной multi-media группой (корреляция `topics-album`), per-dest once.
- Амбивалентные ошибки доставки (`delivery_unknown`) — без слепого повтора; ручное
  verify/retry с status-guard (409) — проверено в prod (smoke 26/26).
- Manual-forward ledger на месте (v13, 0 строк — владелец ещё не пользовался; дедуп 409 +
  allow_duplicate покрыт автотестами).
- **Two-account acceptance (FR-11) BLOCKED_OWNER**: нужен второй реальный reading-аккаунт
  владельца. Сценарий готов: `docs/qa/3.13.0/android-acceptance.md`, блок G.

## 8. Android acceptance

**Статус: BLOCKED_OWNER** (нужен реальный Android-Telegram владельца).

Сценарий полностью готов: `docs/qa/3.13.0/android-acceptance.md`, блоки A–G
(A: вход/пароль, B: каталог/поиск, C: preview, D: видео-стриминг/seek, E: редактор описания,
F: очередь/топики, G: multi-account). Приложение открывается через публичный адрес;
Funnel-оригин подтверждён работоспособным, Worker B временно недоступен из-за внешнего
инцидента Cloudflare — на Android-тест через Funnel-адрес это не влияет.

## 9. BLOCKED_OWNER (полный список)

1. **Real-TG two-account acceptance (FR-11)** — нужен второй reading-аккаунт владельца
   (сценарий: android-acceptance.md, блок G).
2. **Android-приёмка (блоки A–F)** — владелец запускает сценарий в реальном
   Android-Telegram Mini App.
3. (опционально) использование manual-forward и explicit-подписей в реальной эксплуатации —
   механизмы покрыты тестами, но в prod ещё не применялись (forwarded=0, explicit=0);
   первое реальное применение — естественная проверка.

Всё остальное (код, тесты, деплой, prod-доказательства) закрыто.

## 10. Остаточные риски и приоритеты

| # | Риск / остаток | Приоритет | Комментарий |
|---|---|---|---|
| 1 | Worker B (Cloudflare Worker-прокси) недоступен: внешний TLS-инцидент Cloudflare | Medium | Mini App доступен по Funnel-оригину; повторная проверка по edge-IPs из публичного DNS (`--resolve`) после восстановления; НЕ зона mymp4 |
| 2 | custom-forward: форматирование оригинала (entities) теряется → plain text | Low | задокументировано (known-limitations); опциональная T1.7, не в обязательных ТЗ |
| 3 | `truncated` флаг в API, отдельного визуального маркера «обрезано» нет | Low | счётчик длины в UI есть; флаг для интеграций |
| 4 | live-ссылки на удалённые сообщения не проверяются | Low | технически дорого; честный fallback задокументирован |
| 5 | legacy-фотоальбомы (без видео) не попадают в очередь | Low | историческое поведение, задокументировано |
| 6 | исходный автор может отредактировать оригинал после захвата: auto-send использует live-текст, preview показывает snapshot | Low | edge-case, задокументировано |
| 7 | dead_letter=6 (`message not found`) — исходные сообщения удалены в TG | Info | честное состояние, не дефект |

## 11. Точные действия владельца

1. **Android-приёмка** (30–60 мин): открыть Mini App через
   `https://mysw.taildbba3c.ts.net/` (Funnel-оригин) в Android-Telegram и пройти блоки
   A–G из `docs/qa/3.13.0/android-acceptance.md` (пароль `/start` → сообщение-пароль,
   поиск, preview, видео №58837: старт/пауза/seek 75%/Wi-Fi⇄LTE, редактор описания,
   очередь/топики).
2. **Multi-account** (если планируются ещё reading-аккаунты): добавить второй аккаунт
   в Mini App (QR) и пройти блок G того же документа.
3. При желании — опробовать в реальной эксплуатации: явную подпись («Маска») и
   ручную пересылку (история/дедуп) — механики готовы.

## 12. Рекомендация по hotfix

**Hotfix 3.13.1 ПРименён 14.12 (вечер)** — единственный реальный дефект, найденный
в ходе closeout (500 на `/api/events` для legacy queue-задач без поста, §4.1):
None-safe `PostStore._row` + регрессионный тест, 553 passed / Docker EXIT=0,
задеплоен и проверен в production (`/api/events` → 200).

Дальнейших hotfix-ов не требуется:

- Критичных дефектов в 3.13.0 нет: 553 автотеста, Linux Docker EXIT=0,
  48/48 frontend, E2E 21/21 (fixture), 12/12 (prod-стриминг), 19/19 (prod-workflow),
  26/26 (prod-smoke), 0 JS-ошибок в трёх браузерных прогонах.
- Все P0 (двойные отправки, race альбомов, сломанная маска, утечка session_path,
  кнопка до авторизации) закрыты и подтверждены доказательствами (§4).
- Единственный действующий инцидент (Worker B / Cloudflare TLS) — внешний, не требует
  изменений кода mymp4; действие = периодическая перепроверка публичного пути
  (14.12 вечер: Worker B всё ещё недоступен — rc=7 на 2 IPv6-edges; Funnel-оригин
  200 с публичного edge — публичный путь работает).
