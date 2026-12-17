# Release report — MYMP4 3.15.0 (ветка feat/product-completion, НЕ развёрнута)

Дата: 16.12.2026, актуализировано 17.12.2026 (FINAL BLOCKER CLOSURE pass).
Prod: 3.14.3 @16e2579 (неизменён, деплоя 3.15.0 нет). Версия ветки 3.15.0
(schema v16). Деплой — только после явного одобрения владельца.

## Состав релиза

Коммиты `df517f8`…`ee8c5a3` — продукт 3.15.0 (FR-01…FR-11, schema v14/v15/v16);
`46bcd03`…`0c3eaee` — correctness pass; `f4140b0`…`3657c39` — FINAL DATA
INTEGRITY PASS; `19132e2`…`3a62c92` — FINAL CORRECTNESS FIXES pass;
**`b82e817`, `376cf9c`, `344bb51`, `37ae1cb` — FINAL BLOCKER CLOSURE pass
(этот отчёт)**:

- `b82e817` — **P0 атомарность `capture_album()`**: вся write-дорожка
  (создание/поиск поста, merge `post_items`, перенумерация позиций,
  `file_names_l`, rebuild `meta_json`) исполняется внутри ОДНОГО
  `SAVEPOINT tgv_capture_album`; любой сбой = `ROLLBACK TO` + `RELEASE`
  (сбрасывают РОВНО изменения этой операции). Раньше защита покрывала
  только `_rebuild_meta_json` — сбой на любом раннем шаге оставлял частичные
  записи в открытой транзакции, а следующий шаг `_flush_album` — это
  `IntakeErrorStore.record()` с `commit()` на ТОМ ЖЕ thread-соединении:
  частичный альбом мог уехать в базу собственным коммитом журнала ошибок.
  Fault-injection тесты A–F (`FlakyConn` — инъекция в единственной выбранной
  SQL-точке, все остальные statements реальные): A сбой вставки 2-го элемента,
  B/B2 сбой `file_names_l`/перенумерации, C усиленный before/after полного
  состояния + провал новой группы, D ПРОДАКШЕН-ПОСЛЕДОВАТЕЛЬНОСТЬ
  (capture failed → IntakeErrorStore.record commit → ошибка journalized,
  альбом отсутствует, ретрай работает), E чистое соединение после rollback
  (`in_transaction==0`, чужой commit не воскрешает остатки), F чужая
  незавершённая транзакция вызывачика переживает наш rollback.
- `376cf9c` — **P1 приоритет INCOMPATIBLE > UNKNOWN** на ОБОИХ путях
  (Topics `route_preview` + legacy `_legacy_route_preview`): доказанное
  нарушение больше не маскируется неизвестными полями. Единственное честное
  исключение: при ПОЛНОМ отсутствии метаданных (пост до v16) файловый отказ
  `evaluate()` — «невозможно проверить» (`rules.file_refusal_is_unverifiable`),
  то есть UNKNOWN, а не доказанное нарушение. Frontend: маршрутная панель
  бьет бакеты по backend `state` (единый источник истины) вместо
  пересчёта из reason+fields — смешанная запись (доказанное нарушение +
  неизвестные поля) раньше отрисовывалась как UNKNOWN; теперь ✕ с причиной и
  честным хвостом «не проверено: …». Тесты: `tests/test_tri_state_priority.py` —
  8 обязательных комбинаций через реальный JSON API на обоих путях + invariant
  отправки (unknown исключены из `destinations`). E2E B5: смешанный кейс D7/D8
  в реальном UI на 360px (топик FR06-MIX в fixture).
- `344bb51` — **P1 C7 точные destination/topic**: `compare_witnesses()`
  раньше сравнивал `dest_topic` только при `expected_topic is not None` и
  вообще не проверял `reply_to` sink. Теперь `expected_topic` (sentinel —
  opt-out только явным пропуском) сравнивается ТОЧНО по каждому элементу
  обеих сторон, включая ожидаемый `None` (канал не несёт топики; ненулевой
  топик там — ошибка маршрутизации). Тесты T1–T8: неожиданный HTTP-топик
  при ожидаемом None; неожиданный `reply_to` sink; отсутствующий топик в HTTP
  и в sink при ожидаемом 42; HTTP верен, sink неверен (sink решает один);
  корректные топики проходят; одиночный ошибочный элемент падает по индексу;
  пропущенное ожидание — единственный opt-out. Расширенное доказательство
  слепой зоны: старая guarda дословно принимала порчу T1.
- `37ae1cb` — E2E: FR06-MIX пост инжектируется до открытия вкладки постов
  (иначе DOM его не рендерил — D7/D8 исполняются против полного списка).

Ранее (без изменений в этом pass): FINAL CORRECTNESS FIXES (`19132e2` meta-merge,
`5e88e1d` три состояния, `91a1ff7` C7 последовательности, `9a90fba`+`b90cc45`+`f874d7b`
CI: все node-тесты, browser-e2e job, 60-секундный H.264 mp4+faststart-ассет);
P1 status-guard + журнал приёма (v14); FR-03 ноль тихих потерь; FR-04 кадры;
FR-05 caption-лимиты/режимы; FR-06 блок назначения; FR-07 per-post действия;
FR-08 link/ext/MIME (v15); FR-09 полный предпросмотр; FR-10 пароль/lockout;
FR-11 readable_accounts; v16 `posts.meta_json` + recover_album + visual cards.

Ранее (без изменений в этом pass): P1 status-guard + журнал приёма (v14);
FR-03 ноль тихих потерь; FR-04 кадры; FR-05 caption-лимиты/режимы; FR-06
блок назначения; FR-07 per-post действия; FR-08 link/ext/MIME (v15); FR-09
полный предпросмотр; FR-10 пароль/lockout; FR-11 readable_accounts;
v16 `posts.meta_json` + recover_album + visual cards.

## Проверки (HEAD `37ae1cb`; код-коммиты этого pass: `b82e817`, `376cf9c`,
`344bb51`, `37ae1cb` — между ними docs не смешивался)

- pytest Windows: **796 collected, EXIT=0** (794 pass + 2 skip POSIX-only:
  `test_startup_shutdown.py:244`, `test_telegram_resilience_20261212.py:180`).
  Прирост к 771: +6 atomicity fault-injection (всего в meta_merge-файле 12),
  +10 tri-state приоритета, +9 C7 destination/topic.
- pytest Docker/Linux: EXIT=0, все точки зелёные (796).
- node: ui-logic 23/23, ui-ops 23/23, ui-posts 9/9 — все три файла
  исполняются и локально, и в CI.
- ruff `app/ app.py`: All checks passed.
- Browser E2E (fixture, Chromium): `e2e_fr_completion` **28/28** (C7-свидетели
  60/60/60 полными последовательностями с ТОЧНЫМ сравнением topic/reply_to,
  `violations=[]`; состояния FR-06 D1–D8 включая смешанный кейс; мобильный
  viewport 360px), `e2e_3141_reliability` **41/41**. Оба набора ALSO в CI.
- Миграции: `test_migration_v16` 4/4 — на обеих платформах.

## Хронология проверок (этот pass)

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| pytest целевой (atomicity A–F + meta merge) | `b82e817` | Windows | 12/12, EXIT=0 | qa-artifacts/mm4.txt |
| pytest целевой (tri-state 8 комбинаций + unknown_states) | `376cf9c` | Windows | 39/39, EXIT=0 | qa-artifacts/tp4.txt |
| pytest целевой (C7 T1–T8 + существующие) | `344bb51` | Windows | 21/21, EXIT=0 | — |
| E2E fr_completion (28/28, C7 60×3, D7/D8) | `37ae1cb` | Windows, Chromium | ok=true | qa-artifacts/e2e_c7mix.log |
| E2E 3141 (41/41) | `37ae1cb` | Windows, Chromium | ok=true | qa-artifacts/e2e_rel_fin.log |
| pytest полный (796) | `37ae1cb` | Windows + Docker Linux | EXIT=0 обе | qa-artifacts/full1.txt, full_linux2.txt |
| node ×3 файла | `37ae1cb` | Windows | 23+23+9, 0 fail | — |
| CI (backend + frontend ×3 + browser-e2e) | `37ae1cb` | GitHub Actions | **GREEN, run 50045162888**; логи job'ов просмотрены построчно | e2e-reports artifact |

Первый запуск run 50045162888 упал ТОЛЬКО на инфраструктуре раннера
(`packages.microsoft.com` 403 при apt-обновлении внутри `playwright
--with-deps`, exit 100 — не код проекта); `gh run rerun --failed` — все
три job'а success. Промежуточные прогоны отладки (D7 на незакоммиченных
правках) доказательствами не являются.

## Треки статусов (честно)

| Трек | Статус |
|---|---|
| IMPLEMENTATION | DONE (P0 атомарность capture_album + P1 приоритет три-стейта + P1 C7 topic/reply_to закрыты в этом pass) |
| AUTOMATED_TESTS | DONE (796 pytest ×2 платформы + 55 node ×3 файла + ruff clean) |
| E2E_ACCEPTANCE | PASS (fixture-браузер: 28/28 + 41/41, оба набора в CI) / NOT_TESTED (prod, real TG, Android) |
| REAL_TELEGRAM_ACCEPTANCE | BLOCKED_OWNER (двухаккаунтный сценарий готов) |
| ANDROID_ACCEPTANCE | BLOCKED_OWNER (нужно реальное устройство) |
| PRODUCTION_ACCEPTANCE | NOT_TESTED (ветка не развёрнута; разрешения нет) |
| CI | **GREEN run 50045162888 на `37ae1cb`** — все три job'а success, логи проверены: backend (ruff «All checks passed!» + pytest 100% без единого F), frontend (23/23, 23/23, 9/9 — отдельными шагами), browser-e2e (e2e_fr_completion ok=true 28 проверок, C7 witnesses 60/60/60 `violations=[]`, D7 смешанный кейс «✕ FR06-MIX: найдено запрещённое слово … не проверено: duration»; e2e_3141 ok=true). История: первый attempt — только infra-flake раннера (MS repo 403), rerun зелёный; greens ранее: 50019553900 (`3a62c92`), 50016276838 (`f874d7b`) |

ША-разделение (без ложных циклических ссылок): реализация проверена на
`b82e817`…`37ae1cb`; CI run 50045162888 подтверждает именно `37ae1cb`;
документационный коммит этого pass следует ЗА run-ом и подтверждается
отдельным CI-прогоном на новом HEAD (см. test-evidence.md).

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