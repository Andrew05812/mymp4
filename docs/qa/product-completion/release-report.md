# Release report — MYMP4 3.15.0 (ветка feat/product-completion, НЕ развёрнута)

Дата: 16.12.2026, актуализировано 17.12.2026 (FINAL CORRECTNESS FIXES pass).
Prod: 3.14.3 @16e2579 (неизменён, деплоя 3.15.0 нет). Версия ветки 3.15.0
(schema v16). Деплой — только после явного одобрения владельца.

## Состав релиза

Коммиты `df517f8`…`ee8c5a3` — продукт 3.15.0 (FR-01…FR-11, schema v14/v15/v16);
`46bcd03`…`0c3eaee` — correctness pass; `f4140b0`…`3657c39` — FINAL DATA
INTEGRITY PASS; **`19132e2`, `5e88e1d`, `91a1ff7`, `9a90fba` — FINAL
CORRECTNESS FIXES pass (этот отчёт)**:

- `19132e2` — **P0 FR-06**: `PostStore.capture_album()` при КАЖДОМ merge
  пересобирает `posts.meta_json` из ПОЛНОГО канонического состава (merge
  старых+новых метаданных по msg_id, дедуп, порядок == `post_items.pos`,
  якорь — из строки `posts.origin_msg_id`, не из минимального id поздней
  пачки; восстановимый якорь иначе — честный unknown). Всё в ОДНОЙ
  транзакции с merge элементов: сбой = полный откат, ретрай безопасен.
  Тесты A–E (`tests/test_fr06_meta_merge.py`, 6 шт., читая реальные строки
  SQLite/PostStore): merge 101+102/102+103, поздний запрещённый элемент
  через РЕАЛЬНЫЙ route-preview + rules-проверку, пачки не по порядку
  (канонический якорь), чужие метаданные как якорь запрещены, идемпотентность,
  откат транзакции.
- `5e88e1d` — **P1 FR-06**: три честных состояния маршрута
  COMPATIBLE / INCOMPATIBLE / UNKNOWN. `rules.preview_sufficiency()` (preview:
  каждый активный фильтр, данные которого непроверяемы — включая ext/MIME для
  постов до v16) + `rules.active_filter_gaps()` (send-path: непроверяемый
  обязательный фильтр = permanent dead-letter, никогда «тихий pass»).
  `route_preview` отдаёт `state` в каждой записи + отдельный список
  `unknown_destinations` (контракты `route`/`destinations` не сломаны).
  UI: зелёная ✓ только у подтверждённого; «⚠ Совместимость не подтверждена
  (потенциально)» + список недостающих полей для UNKNOWN; ✕+причина для
  INCOMPATIBLE; одинаково для legacy и Topics. 17 тестов через реальный JSON
  API (`tests/test_fr06_unknown_states.py`).
- `91a1ff7` — **P1 FR-09 C7**: тройной свидетель сравнивает ПОЛНЫЕ
  ПОСЛЕДОВАТЕЛЬНОСТИ (порядок, кратность через Counter, extras/misses, длины,
  dest_channel/dest_topic/mode каждого HTTP-запроса и фактический destination
  каждой записи sink). Fake sink хранит КАЖДУЮ отправку отдельно (порядок,
  kind, msg id, dest, reply_to — QA-атрибуты fixture, продуктовый контракт не
  тронут). 12 тестов компаратора (`tests/test_c7_witnesses.py`): 10
  негативных искажений + baseline + доказательство слепой зоны set-сравнения.
  Browser E2E фаза B5: три состояния через реальный UI на мобильном viewport
  360px.
- `f874d7b` — **CI asset**: 60-секундный H.264 mp4+faststart вместо lavfi
  webm (webm без Duration-элемента в заголовке → Chromium duration=Infinity →
  фаза F «seek to 90%» никуда не идёт; воспроизведено локально генератором
  CI; проверено с этим ассетом: 41/41 + 26/26).
- `9a90fba` — **CI**: frontend-job исполняет ВСЕ node-тесты продукта
  (раньше `tests/ui-posts.test.mjs` не запускался вообще — честный пробел
  run 49946824825); новый `browser-e2e` job: playwright+chromium,
  CI-сгенерированный webm-ассет, оба E2E-набора на изолированном fixture
  (без реального Telegram), JSON-отчёты артефактами, pipefail.

Ранее (без изменений в этом pass): P1 status-guard + журнал приёма (v14);
FR-03 ноль тихих потерь; FR-04 кадры; FR-05 caption-лимиты/режимы; FR-06
блок назначения; FR-07 per-post действия; FR-08 link/ext/MIME (v15); FR-09
полный предпросмотр; FR-10 пароль/lockout; FR-11 readable_accounts;
v16 `posts.meta_json` + recover_album + visual cards.

## Проверки (HEAD `f874d7b`; между `9a90fba` и `f874d7b` — только ci.yml
и docs, код приложения не менялся)

- pytest Windows: **771 collected, EXIT=0** (769 pass + 2 skip POSIX-only:
  `test_startup_shutdown.py:244`, `test_telegram_resilience_20261212.py:180`).
- pytest Docker/Linux: EXIT=0, все точки зелёные.
- node: ui-logic 23/23, ui-ops 23/23, **ui-posts 9/9** — все три файла
  теперь исполняются и локально, и в CI.
- ruff `app/ app.py`: All checks passed.
- Browser E2E (fixture, Chromium): `e2e_fr_completion` **26/26** (C7-свидетели
  60/60/60 полными последовательностями + три состояния FR-06 + мобильный
  viewport), `e2e_3141_reliability` **41/41**. Оба набора теперь ALSO в CI.
- Миграции: `test_migration_v16` 4/4 (идемпотентность, integrity_check,
  foreign_key_check, старые строки meta=NULL) — на обеих платформах.

## Хронология проверок (этот pass)

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| pytest целевой (meta merge A–E) | `19132e2` | Windows | 6/6, EXIT=0 | — |
| pytest полный + fr03/intake/v16/processor | `5e88e1d` | Windows | 771 collected, EXIT=0 | qa-artifacts/full_f.txt |
| node ×3 файла | `5e88e1d` | Windows | 23+23+9, 0 fail | — |
| E2E fr_completion (26/26, C7 60×3) | `91a1ff7` | Windows, Chromium | ok=true | qa-artifacts/e2e_pc8.json |
| E2E 3141 (41/41) | `9a90fba` (после portability) | Windows, Chromium | ok=true | qa-artifacts/e2e_3141_final.json |
| pytest полный | `9a90fba` | Docker Linux | EXIT=0 | — |
| CI (backend + frontend ×3 + browser-e2e) | `f874d7b` | GitHub Actions | **GREEN, run 50016276838**; логи job'ов просмотрены построчно | e2e-reports artifact |

Промежуточные прогоны этого pass (D1–D6 отладка фазы B5) выполнялись на
незакоммиченных правках и в отчёте не фигурируют как доказательства —
доказательства — только прогоны на зафиксированных SHA выше.

## Треки статусов (честно)

| Трек | Статус |
|---|---|
| IMPLEMENTATION | DONE (P0 meta-merge + P1 UNKNOWN-состояния + P1 C7 закрыты в этом pass) |
| AUTOMATED_TESTS | DONE (771 pytest ×2 платформы + 55 node ×3 файла + ruff clean) |
| E2E_ACCEPTANCE | PASS (fixture-браузер: 26/26 + 41/41, оба набора в CI) / NOT_TESTED (prod, real TG, Android) |
| REAL_TELEGRAM_ACCEPTANCE | BLOCKED_OWNER (двухаккаунтный сценарий готов) |
| ANDROID_ACCEPTANCE | BLOCKED_OWNER (нужно реальное устройство) |
| PRODUCTION_ACCEPTANCE | NOT_TESTED (ветка не развёрнута; разрешения нет) |
| CI | **GREEN run 50016276838 на финальном `f874d7b`** — все три job'а success, логи проверены: backend (ruff clean + pytest exit 0), frontend (ui-logic 23/23, ui-ops 23/23, ui-posts 9/9 — отдельными шагами), browser-e2e (e2e_fr_completion ok=true 26 проверок со свидетелями 60/60/60 и тремя состояниями FR-06; e2e_3141 ok=true 41/41; JSON-отчёты в артефакте e2e-reports). История промежуточных: 50012241929 (`b90cc45`) упал ТОЛЬКО на webm-ассете (чин `f874d7b`), 50011103037 (`9a90fba`) — только ffmpeg-127; greens ранее: 49946824825 (`3657c39`), 49946081041 (`494cd64`) |

## План деплоя (по одобрению владельца)

1. Backup: `data/data.db` (sqlite backup API) + integrity_check +
   `git archive` кода.
2. `git checkout <release-sha>`; миграции v14/v15/v16 выполняются приложением
   аддитивно при старте.
3. `systemctl restart tg-video.service`; journalctl; healthz;
   telegram_connected=true; ~30 с на Flowseal-churn.
4. Smoke: свежий initData → workflow E2E (23/23) → probe TTFB → SHA/version.
5. Rollback: `git checkout 16e2579 && systemctl restart` (старый код
   игнорирует новые таблицы/колонки — совместимо).