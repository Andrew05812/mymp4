# Release report — MYMP4 3.15.0 (ветка feat/product-completion, НЕ развёрнута)

Дата: 16.12.2026, актуализировано 17.12.2026 (финальный correctness-pass).
Prod: 3.14.3 @16e2579 (неизменён). Версия ветки поднята до
3.15.0 (аддитивные фичи + schema v14/v15). Деплой — только после явного
одобрения владельца.

## Состав релиза (коммиты `df517f8`…`a9d965c`)

- P1: status-guard `verify_and_retry` (класс дублей); журнал ошибок приёма
  (schema v14); три бага честности UI.
- FR-03: ноль тихих потерь элементов альбома на всех путях — capture держит
  группу целиком + журнал `album_overflow`; auto-send аномальную группу
  отклоняет (dead-letter), ручная — 409 с деталями; `[:10]` и молчаливые
  подмены удалены из обоих путей отправки.
- FR-04: «Новый кадр» в меню карточки + реальное обновление кадра в UI.
- FR-05: лимиты 1024/4096 kind-aware + серверный caption-preview + режимы.
- FR-06: блок «Предполагаемое назначение» в превью — реальный движок
  маршрутизации (topics ✓/✕ с причинами, legacy-канал + совместимость),
  отдельно от истории доставок + пауза видео по backdrop.
- FR-08: тип `link`, ext/MIME-фильтры, keyword_mode для exclude (schema v15).
- FR-09: предпросмотр КАЖДОГО выбранного поста (без cap 50, с per-post
  ошибкой/ретраем, отправка заблокирована до полного предпросмотра,
  отправляется снимок просмотренных id) + per-post результаты; исправлен
  реально пустой список назначений (`window.S` → `window.tgvState`).
- FR-01: ссылки на источник в истории/очереди/журнале; честная навигация.
- FR-11: `readable_accounts` в каталоге (бейдж «👤 ×N»).

## Проверки (финальный correctness-pass, HEAD `a9d965c`)

- pytest Windows: EXIT=0 (695 собрано: 693 pass + 2 skip, skip = POSIX-only).
- pytest Docker/Linux: EXIT=0.
- node: 54/54. ruff `app/ app.py`: All checks passed.
- Browser E2E (fixture, Chromium): `e2e_3141` 41/41 ×2 + повторный 41/41 после
  изменений; новый `e2e_fr_completion` 15/15 ×2 (FR-03/06/09 через реальный UI).

## Треки статусов (честно)

| Трек | Статус |
|---|---|
| IMPLEMENTATION | DONE (final-pass + FINAL DATA INTEGRITY PASS: FR-02/03/06/09 закрыты; остаток — только BLOCKED_OWNER/прод-треки) |
| AUTOMATED_TESTS | DONE (736 pytest ×2 платформы + 55 node + ruff clean) |
| E2E_ACCEPTANCE | PASS (fixture-браузер: 41/41 ×3, 19/19 с тройным свидетелем preview==HTTP==sink) / NOT_TESTED (prod, real TG, Android) |
| REAL_TELEGRAM_ACCEPTANCE | BLOCKED_OWNER (двухаккаунтный сценарий готов) |
| ANDROID_ACCEPTANCE | BLOCKED_OWNER (нужно реальное устройство) |
| PRODUCTION_ACCEPTANCE | NOT_TESTED (ветка не развёрнута; разрешения нет) |
| CI | **GREEN** — PR #2 run **49946081041** на SHA **`494cd64`** (Python 3.12 backend: success; Frontend logic (node): success). История: 49924508642 на `0c3eaee` (correctness-pass), 49923749298 на `569a48e`; промежуточные `a6a8301`/`bd0d40a` были красными из-за старого ассерта в `test_multiaccount_3130` (исправлено в `a9d965c`) |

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