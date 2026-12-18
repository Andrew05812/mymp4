# Implementation plan — MYMP4 product completion

Выполнялся последовательно, без остановок после аудита. Этапы:

## Этап 0 — read-only аудит (DONE)
- Бейзлайн: `main` = `44c7d66`, дерево чистое; prod 3.14.3 @16e2579 активен,
  healthz ok, telegram_connected=true.
- Два read-only subagent-аудита (backend/frontend) → отчёты в gitignored
  `qa-artifacts/product-audit-{backend,frontend}.md`: честные per-FR вердикты с
  file:line-доказательствами и приоритизированными списками дефектов.
- Рабочая ветка `feat/product-completion` создана от `main`.

## Этап 1 — критические дефекты P1 (DONE)
1. `df517f8` — `Queue.verify_and_retry` выполнял голый
   `UPDATE ... WHERE id=?`, сбрасывая ЛЮБОЕ состояние (включая succeeded/sending)
   в pending = класс дублей отправки. Исправлено `AND status=?` + `STATUS_UNKNOWN`;
   эндпоинт теперь различает 404 (нет задачи) и 409 (неверное состояние + текущий
   статус). Регрессия: `test_verify_and_retry_guard_rejects_non_unknown_states`.
2. `bf64e16` — FR-02: ошибки приёма (capture/enqueue) раньше только логировались;
   оператор не видел ни причину, ни возможности повтора. Новый журнал
   `intake_errors` (schema v14, аддитивно), never-raise запись с dedup,
   API (list/dismiss/retry), UI-блок в панели очереди.
3. `50d87c8` — три бага честности UI: bulk-forward считал `{ok:false}` успехом;
   регенерация кадра не обновляла уже отрисованные `<img>`; потеря авторизации
   в сессии глоталась (теперь 401/403-access → повторный auth-gate).

## Этапы 2–6 — требования FR (DONE)
- FR-05 `c596115`: лимиты подписи + серверный preview-рендер черновика.
- FR-08 `6d2d366`: тип `link`, ext/MIME-фильтры, keyword_mode для exclude.
- FR-09 `4fcd8f9`: предпросмотр выбранных + per-post результаты отправки.
- FR-01/FR-06 `251212a`: навигация к источнику, пауза видео по backdrop.
- FR-04 `364bd93`: «Новый кадр» в меню карточки.
- FR-03/FR-11 `9d8547d`: честные 409 вместо усечения альбомов; readable_accounts.

## Этап 6.5 — финальный correctness-pass перед мерджем (DONE, 17.12.2026)
- FR-03 P0 `46bcd03`: ноль тихих потерь элементов альбома на ВСЕХ путях
  (capture без усечения + журнал `album_overflow`; `_fetch_album` → None при
  сбое = отказ вместо подмены; >10/missing-media = permanent dead-letter).
  Новый `tests/test_fr03_album_integrity.py` (21 тест); контракт in
  test_capture/test_multiaccount_3130 переписан под без-потерь модель.
- FR-09 `a6a8301`: предпросмотр каждого выбранного поста (убран cap
  `slice(0,50)` и глотание ошибок; батчи, generation-guard, per-post
  retry/drop, блокировка отправки до полного предпросмотра, снимок id).
  UI-фикс `95026d7`: список назначений был реально пуст (`window.S` не
  существовал → `window.tgvState`).
- FR-06 `bd0d40a`: «Предполагаемое назначение» в превью через реальный
  backend-движок (`route_topics` + тот же `rules.evaluate`); отдельный
  тест route-preview (legacy + topics вердикты).
- Новый browser E2E `tests/e2e/e2e_fr_completion.py` (15 проверок ×2,
  15/15 ok=true); fixture_app доведён до паритета с продом (intake_store,
  send_file kwargs). Полный регресс: pytest 695 ×2 платформы EXIT=0,
  node 54/54, ruff чисто, `e2e_3141` 41/41 повторный.

## Этап 7 — сквозная проверка (DONE)
- Полный pytest (Windows): EXIT=0 (до pass: 673; после: 695 собрано, 693 pass + 2 skip).
- Полный pytest (Docker/Linux `mp4linux-base`): EXIT=0.
- Node-тесты фронтенда: 52/52 (после pass: 54/54).
- Browser E2E `tests/e2e/e2e_3141_reliability.py` на fixture-сервере: 41/41 ×2
  + повторный после pass 41/41, ok=true, EXIT=0; новый `e2e_fr_completion.py`
  15/15 ×2 (FR-03/06/09 через реальный UI).
- `ruff check app/ app.py` — чисто.

## Этап 8 — документация и публикация (DONE)
- Версия ветки поднята до 3.15.0 (cache-buster `?v=3.15.0`); прод НЕ трогался.
- Документация в `docs/qa/product-completion/` (этот каталог).
- Push всех коммитов; ожидание/проверка GitHub Actions на финальном HEAD.

## Развёртывание
НЕ выполнялось намеренно: авто-деплой без отдельного разрешения владельца
запрещён. План деплоя (backup → integrity → миграции v14+v15 → restart →
smoke → приёмка) будет выполнен только по явному одобрению.
## FINAL DATA INTEGRITY & ACCEPTANCE PASS (17.12.2026)

Выполнено после correctness-pass, до мерджа PR #2:

1. `f4140b0` — FR-03 P0: `PostStore.get_by_grouped_id` + единый
   `processor.verify_album_group` (канонический состав как истина; оба пути
   маршрутизации; дубли дедуплицируются; отсутствующий стор = retry, не
   «правдоподобная» отправка). Матрица 2-of-3/4-of-5/9-of-10 на обоих путях.
2. `c84360e` — FR-02/03: `PostCapture.recover_album` (атомарное восстановление
   ЦЕЛОЙ группы по списку id из журнала: fetch всех → проверка
   существования/grouped_id/медиа → один `capture_album` → верификация
   PostStore; идемпотентно, merge-safe); `album_overflow`: backend 409 +
   UI без «Повторить».
3. `ee7b04a` — FR-06: schema v16 `posts.meta_json` (реальные метаданные
   capture-time); preview и отправка на одних и тех же правилах
   (`meta_sufficiency`, `album_item_violations`); старые посты — честный
   unknown; parity-контракт-тесты.
4. `55467d8` — FR-09: визуальные карточки предпросмотра (все элементы альбома,
   миниатюры, детали документа, полный текст, ссылка); E2E тройной свидетель;
   `CURRENT_VERSION=16` + тесты миграций.

## FINAL CORRECTNESS FIXES PASS (17.12.2026)

1. `19132e2` — FR-06 P0: `PostStore._rebuild_meta_json` — meta_json
   пересобирается из ПОЛНОГО `post_items` при каждом `capture_album`
   (merge старых+новых метаданных по msg_id; дедуп; порядок == pos; якорь —
   из строки posts, честный unknown при невозможности восстановление);
   одна транзакция с merge элементов (сбой = откат всего).
2. `5e88e1d` — FR-06 P1: `rules.preview_sufficiency` (preview-unknown модель,
   включая ext/MIME для постов до v16) + `rules.active_filter_gaps` (send:
   непроверяемый обязательный фильтр = permanent dead-letter, не silent
   pass); `route_preview.state` + `unknown_destinations`; UI ✓/⚠/✕ с
   testids; 17 сценариев через JSON API.
3. `91a1ff7` — FR-09: `compare_witnesses` (полные последовательности,
   Counter-кратность, длины, dest/mode/topic каждого запроса, dest каждой
   записи sink); fixture-sink хранит каждую отправку отдельно; E2E фаза B5
   (три состояния, 360px viewport).
4. `9a90fba` — CI: ui-posts.test.mjs в frontend-job; browser-e2e job
   (playwright+chromium, ffmpeg H.264 mp4+faststart, оба набора, артефакты, pipefail);
   portability E2E-скриптов (tempfile).
