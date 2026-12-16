# Release report — MYMP4 3.15.0 (ветка feat/product-completion, НЕ развёрнута)

Дата: 20.12.2026. Prod: 3.14.3 @16e2579 (неизменён). Версия ветки поднята до
3.15.0 (аддитивные фичи + schema v14/v15). Деплой — только после явного
одобрения владельца.

## Состав релиза (коммиты `df517f8`…`9d8547d`)

- P1: status-guard `verify_and_retry` (класс дублей); журнал ошибок приёма
  (schema v14); три бага честности UI.
- FR-03: никаких молчаливых усечений альбомов (409 с деталями).
- FR-04: «Новый кадр» в меню карточки + реальное обновление кадра в UI.
- FR-05: лимиты 1024/4096 kind-aware + серверный caption-preview + режимы.
- FR-08: тип `link`, ext/MIME-фильтры, keyword_mode для exclude (schema v15).
- FR-09: предпросмотр всех выбранных постов + per-post результаты отправки.
- FR-01: ссылки на источник в истории/очереди/журнале; честная навигация.
- FR-06: пауза видео по backdrop-клику.
- FR-11: `readable_accounts` в каталоге (бейдж «👤 ×N»).

## Проверки

- pytest Windows: EXIT=0 (673 теста, 671 pass + 2 skip).
- pytest Docker/Linux: EXIT=0.
- node: 52/52. ruff `app/ app.py`: чисто.
- Browser E2E (fixture, Chromium): 41/41 ×2, ok=true.

## Треки статусов (честно)

| Трек | Статус |
|---|---|
| IMPLEMENTATION | DONE (кроме FR-06 destination-field: PARTIAL/LIMITATION) |
| AUTOMATED_TESTS | DONE (673 pytest ×2 платформы + 52 node) |
| E2E_ACCEPTANCE | PASS (fixture-браузер ×2) / NOT_TESTED (prod, real TG, Android) |
| REAL_TELEGRAM_ACCEPTANCE | BLOCKED_OWNER (двухаккаунтный сценарий готов) |
| ANDROID_ACCEPTANCE | BLOCKED_OWNER (нужно реальное устройство) |
| PRODUCTION_ACCEPTANCE | NOT_TESTED (ветка не развёрнута; разрешения нет) |
| CI | **GREEN** — PR #2 run 49880745426 (HEAD `0f9cd77`+): backend success (ruff чисто + pytest дошёл до 100% с exit 0), frontend success |

## План деплоя (по одобрению владельца)

1. Backup: `data/data.db` (sqlite backup API) + integrity_check +
   `git archive` кода.
2. `git checkout <release-sha>`; миграции v14/v15 выполняются приложением
   аддитивно при старте.
3. `systemctl restart tg-video.service`; journalctl; healthz;
   telegram_connected=true; ~30 с на Flowseal-churn.
4. Smoke: свежий initData → workflow E2E (23/23) → probe TTFB → SHA/version.
5. Rollback: `git checkout 16e2579 && systemctl restart` (старый код
   игнорирует новые таблицы/колонки — совместимо).