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

## Этап 7 — сквозная проверка (DONE)
- Полный pytest (Windows): EXIT=0, 673 теста собрано (671 pass + 2 skip).
- Полный pytest (Docker/Linux `mp4linux-base`): EXIT=0.
- Node-тесты фронтенда: 52/52.
- Browser E2E `tests/e2e/e2e_3141_reliability.py` на fixture-сервере: 41/41 ×2,
  ok=true, EXIT=0 (реальные Chromium-прогоны на реальном fixture-приложении).
- `ruff check app/ app.py` — чисто.

## Этап 8 — документация и публикация (DONE)
- Версия ветки поднята до 3.15.0 (cache-buster `?v=3.15.0`); прод НЕ трогался.
- Документация в `docs/qa/product-completion/` (этот каталог).
- Push всех коммитов; ожидание/проверка GitHub Actions на финальном HEAD.

## Развёртывание
НЕ выполнялось намеренно: авто-деплой без отдельного разрешения владельца
запрещён. План деплоя (backup → integrity → миграции v14+v15 → restart →
smoke → приёмка) будет выполнен только по явному одобрению.