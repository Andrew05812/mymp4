# MYMP4 — Complete Product Implementation & Acceptance: матрица трассировки

Дата: 20.12.2026. Ветка: `feat/product-completion` (off `main` @44c7d66).
Каноническая нумерация FR-01…FR-11 — из `docs/qa/3.13.0/requirements-traceability.md`
(не переименовывалась). prod остаётся на 3.14.3 @16e2579; изменения этой ветки НЕ
развёрнуты (нужно отдельное разрешение владельца).

Легенда статусов: `DONE / PARTIAL / MISSING / NOT_TESTED / BLOCKED_EXTERNAL /
BLOCKED_OWNER / LIMITATION`. Отдельные треки: IMPLEMENTATION / AUTOMATED_TESTS /
E2E_ACCEPTANCE / REAL_TELEGRAM_ACCEPTANCE / ANDROID_ACCEPTANCE / PRODUCTION_ACCEPTANCE / CI.

## Сводная таблица

| FR | Заголовок (канонический) | Реализация | Автотесты | Изменения этой ветки (коммиты) |
|---|---|---|---|---|
| FR-01 | Гиперссылки и навигация | DONE | DONE (node 22 в ui-ops) | `251212a` — источник в истории/очереди/журнале — реальная ссылка (`data-gosrc` → каталог постов); мёртвый `navigateToSource` (несуществующий `window.state`) заменён честной навигацией + подсветкой карточки источника |
| FR-02 | Полноценное управление очередью | DONE | DONE (test_intake_errors 8, test_verify_and_retry_guard) | `df517f8` — status-guard `verify_and_retry` (класс дублей отправки: сброс из ЛЮБОГО состояния; теперь `AND status=?` + честные 404/409); `bf64e16` — журнал ошибок приёма (schema v14 `intake_errors`): dedup, «Повторить»/«Скрыть» в UI, retry через `_intake_readd` |
| FR-03 | Альбомы целиком | DONE | DONE (существующий альбомный набор + новые 409-ветки) | `9d8547d` — отмена молчаливого усечения альбомов: secondary-путь — 409 с точными позициями отсутствующих элементов; primary-путь — 409 с числом пропавших; >10 элементов (жёсткий лимит TG) — явный отказ вместо `[:10]` |
| FR-04 | Случайный кадр + регенерация | DONE | DONE (e2e 41/41 ×2, node) | `364bd93` — «Новый кадр» в меню карточки (⋯), не только в превью; disable + честная ошибка (busy/ffmpeg); `50d87c8` — реinydration видимых `<img>` (rehydratePostThumbs + refreshPostCatalogs), старый кадр больше не «залипает» |
| FR-05 | Настройка описания/подписи | DONE | DONE (+6 pytest в test_caption_preview и др.) | `c596115` — честные лимиты 1024 (медиа) / 4096 (текст/ссылка) с kind-aware `caption_limit`; защитный clamp на ОБОИХ границах отправки (topics-loop + legacy); новый `POST /api/posts/{id}/caption-preview` — серверный рендер черновика через реальный send-механизм (без персиста); режимы «В начало»/«В конец»/«Удалить»; `applyTemplate` понижен до offline-fallback |
| FR-06 | Точный предпросмотр публикации | PARTIAL | DONE (node) | `251212a` — закрытие превью по backdrop теперь ставит видео на паузу (✕-кнопка уже ставила; backdrop оставлял аудио играть). **PARTIAL**: «поле назначения в превью» не добавлялось — история доставок и маршрут видны в существующих UI; см. known-limitations |
| FR-07 | Полноценные действия для каждой публикации | DONE | DONE (node, e2e) | `50d87c8` — «реальный результат без оптимистичного success»: bulk-forward больше не считает HTTP-200 `{ok:false, status:'delivery_unknown'}` успехом; неизвестная доставка показывается отдельно |
| FR-08 | Топики, типы контента, фильтры | DONE | DONE (+5 pytest rules/file-filters) | `6d2d366` — тип `link` (URL-сущность/URL-текст без медиа) с три-стейт `allow_link` (None → следует `allow_text`, поведение всех существующих конфигураций сохранено); фильтры расширений/MIME (`file_exts`/`file_mimes`, wildcard `type/*`); exclude-ключевики теперь честно читают `keyword_mode`; schema v15 (аддитивные nullable-колонки); UI-чекбоксы «Ссылки» + карточка «Файлы» |
| FR-09 | Глобальный каталог и предыдущие публикации | DONE | DONE | `4fcd8f9` — предпросмотр ВСЕХ выбранных постов перед отправкой (`fwd-selected-preview`) + честная панель результатов по каждому посту (`fwd-results`: доставлено / не подтверждено / ошибка + агрегат); диалог не закрывается автоматически при не-100% ok; `9d8547d` — `readable_accounts` в `/api/state` |
| FR-10 | Доступ по паролю | DONE (3.14.3) | DONE (9 policy + 57 surface) | Без изменений этой ветки; fail-closed Argon2id подтверждён регрессией |
| FR-11 | Многоаккаунтность reading-аккаунтов | PARTIAL | DONE (test_state_surfaces_readable_accounts) | `9d8547d` — каталог источников показывает ВСЕ reading-аккаунты, видимые источник (бейдж «👤 ×N», полный список в title), а не только назначенный. REAL_TELEGRAM_ACCEPTANCE (два аккаунта) — **BLOCKED_OWNER** (сценарий готов) |

## Что осталось незакрытым (честно)

1. **FR-06** — поле назначения в превью поста: PARTIAL (LIMITATION, задокументировано).
2. **FR-11** — двухаккаунтная приёмка в реальном Telegram: BLOCKED_OWNER (нужен второй
   reading-аккаунт владельца; сценарий в `docs/qa/3.13.0/android-acceptance.md`).
3. **Android Mini App real-WebView приёмка**: BLOCKED_OWNER (нужно реальное устройство).
4. **PRODUCTION_ACCEPTANCE ветки**: NOT_TESTED — ветка не развёрнута (нет разрешения);
   прод-приёмка 3.14.3 — NOT_TESTED (ENVIRONMENT_DEGRADED, см. `docs/qa/3.14.3/`).
5. **FR-01.12 / FR-05.9 / FR-08.10** — существующие документированные LIMITATION из
   3.13.0 (живость удалённых сообщений, визуальный флаг «обрезано», явная проверка
   удаления топика с активными задачами) — не менялись.

## Карта коммитов ветки (все опубликованы в `origin/feat/product-completion`)

| Коммит | Тема |
|---|---|
| `df517f8` | P1: status-guard `verify_and_retry` + честные 404/409 |
| `bf64e16` | FR-02: журнал ошибок приёма (schema v14) + API + UI |
| `50d87c8` | P1 ×3: фейковый успех bulk-forward, залипший кадр, тихая потеря авторизации |
| `c596115` | FR-05: лимиты 1024/4096 + серверный caption-preview |
| `6d2d366` | FR-08: тип `link`, ext/MIME-фильтры, keyword_mode для exclude (schema v15) |
| `4fcd8f9` | FR-09: предпросмотр выбранных + честные per-post результаты |
| `251212a` | FR-01: ссылки на источник в истории/очереди/журнале; FR-06: пауза видео по backdrop |
| `364bd93` | FR-04: «Новый кадр» в меню карточки + реальное обновление |
| `9d8547d` | FR-03: без молчаливого усечения альбомов; FR-11: readable_accounts |