# Test evidence — product completion (16–17.12.2026, ветка feat/product-completion)

Все прогоны — на локальном клоне `C:\Users\Andre\projects\mymp4`, ветка
`feat/product-completion`. Секретов в логах нет; env только тестовые
(`API_ID=1 API_HASH=0123… BOT_TOKEN=TEST:BOT OWNER_ID=1 TARGET_CHAT=-100…`).

## Backend (pytest)

| Прогон | Платформа | Результат |
|---|---|---|
| Полный `pytest tests/ --ignore=tests/e2e -q` (до correctness-pass) | Windows, py3.12, `.venv` | EXIT=0; 673 собрано (671 pass + 2 skip) |
| Полный `pytest tests/ --ignore=tests/e2e -q -rs` (после correctness-pass, HEAD `a9d965c`) | Windows, py3.12, `.venv` | EXIT=0; 695 собрано (693 pass + 2 skip). Skip-2 = `asyncio add_signal_handler is POSIX-only` (`test_startup_shutdown.py:244`, `test_telegram_resilience_20261212.py:180`) — платформенные, не новые |
| Полный `pytest tests/ --ignore=tests/e2e -q` (HEAD `a9d965c`) | Docker `mp4linux-base` (Linux, /opt/venv, requirements-dev доустановлен в контейнере) | EXIT=0, все точки зелёные (`qa-artifacts/`, DOCKER_EXIT=0) |
| Целевые: test_fr03_album_integrity (21), test_api_370 route-preview, test_capture, test_intake_errors, test_multiaccount_3130 | Windows | все зелёные |

Прямой summary-строки Windows-пайп не отдавал (известная особенность); критерий —
кода выхода 0. Коллекция пересчитана: 695 (673 + 21 FR-03 + 1 route-preview).

## Frontend (node --test)

- `tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` → **54 pass / 0 fail**
  (после correctness-pass: +1 route-plan pattern, +1 intake-label).
- Тесты этой ветки: журнал приёма (+1), честность bulk-forward (+1),
  rehydrate thumbs (+1), ссылки источника (+1), fwd-preview/results (+2),
  route-plan (+1).

## Browser E2E (Playwright Chromium, fixture-приложение)

`tests/e2e/e2e_3141_reliability.py --port 8099` на REAL fixture app + REAL UI:

| Прогон | Результат |
|---|---|
| run 1 (`qa-artifacts/pc_e2e_run1.json`) | ok=true, 41/41, EXIT=0 |
| run 2 (`qa-artifacts/pc_e2e_run2.json`) | ok=true, 41/41, EXIT=0 |
| после correctness-pass (`qa-artifacts/pc_e2e_3141_after.json`) | ok=true, 41/41, EXIT=0 (fixture changes не сломали регрессию) |

Матрица A–J (пароль-менеджмент, обрыв сети, медленная сеть, seek, обрыв медиа,
истёкший тикет, stall-watchdog, переключение вкладок, first-byte, остановка
медиа при закрытии) — без падений.

`tests/e2e/e2e_fr_completion.py --port 8097` — НОВЫЙ E2E correctness-pass
(15 реальных браузерных проверок FR-03/FR-06/FR-09):

| Прогон | Результат |
|---|---|
| run 1 (`qa-artifacts/pc_fr_e2e_run12.json`) | ok=true, 15/15, EXIT=0 |
| run 2 (`qa-artifacts/pc_fr_e2e_run2final.json`) | ok=true, 15/15, EXIT=0 |

- A (FR-03): аномальная группа 11 элементов — журнал приёма показывает «Аномальный
  альбом» с числом элементов; альбом в каталоге содержит ВСЕ 11 ячеек превью.
- B (FR-06): «Предполагаемое назначение» присутствует, честный вердикт от
  backend-движка, никогда не заявляет доставку, отдельный от истории блок.
- C (FR-09): 60 постов выбрано → предпросмотр показывает ВСЕ 60 (без cap 50);
  один пост с ошибкой загрузки остаётся видимым с «Повторить»; отправка
  заблокирована пока предпросмотр неполный; после ретрая — полный; отправлены
  РОВНО 60 просмотренных id; per-post панель «Итого: 60 ок».

## Lint

- `ruff check app/ app.py` — All checks passed (ruff 0.17.6). Критерий CI не
  нарушался; `tests/` под CI-критерий не входит и не трогался.

## Чего НЕ было

- Реальный Telegram (двухаккаунтный сценарий) — BLOCKED_OWNER.
- Реальный Android WebView — BLOCKED_OWNER.
- Prod-прогон новой ветки — ветка не развёрнута (нет разрешения владельца).
## FINAL DATA INTEGRITY & ACCEPTANCE PASS (17.12.2026, HEAD `55467d8`)

Полная регрессия после исправлений FR-02/03/06/09 (коммиты `f4140b0`,
`c84360e`, `ee7b04a`, `55467d8`):

| Прогон | Платформа | Результат |
|---|---|---|
| Полный `pytest tests/ --ignore=tests/e2e -q -rs` | Windows, py3.12, `.venv` | EXIT=0; **736 собрано** (734 pass + 2 skip POSIX-only). Прирост: +15 FR-03 (36 всего), +12 `test_intake_recovery`, +9 `test_fr06_metadata`, +4 `test_migration_v16`, +1 процессорный тест отклонения элемента альбома |
| Полный `pytest tests/ --ignore=tests/e2e -q` | Docker `mp4linux-base` (Linux, /opt/venv) | EXIT=0 (736). Первый прогон упал на `test_concurrent_password_attempts_never_lose_increments` — ИЗВЕСТНЫЙ отдельный дефект `sqlite3.InterfaceError` в `password_auth.is_allowed` из thread pool (root cause unknown, остаётся открытым); 3/3 повторных прогонов этого теста зелёные, полный прогон EXIT=0 |
| `node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` | node 22 | **55 pass / 0 fail** (+1: album_overflow-строка журнала НЕ имеет кнопки «Повторить») |
| `ruff check app/ app.py` | ruff 0.17.6 | All checks passed |
| `tests/e2e/e2e_fr_completion.py --port 8097` | Playwright Chromium, реальный fixture + реальный UI | **19/19, EXIT=0** (`qa-artifacts/pc_e2e_integrity5.json`). Новые: C5b (0 HTTP-запросов `forward-post` до полного предпросмотра), C7a (60 визуальных карточек), C7b (тела HTTP == просмотренные id), C7c (sink == HTTP == preview). Свидетели: `{"preview": 60, "http": 60, "sink": 60, "expected": 60}` |
| `tests/e2e/e2e_3141_reliability.py --port 8099` | то же | **41/41, EXIT=0** (`qa-artifacts/pc_e2e_3141_integrity.json`) — изменения fixture (реестр внедрённых сообщений, `qa-media-<id>`, `/api/_qa/sent|reset-sent`) регрессию не сломали |
| Миграции v14→v16 | `test_migration_v16` | идемпотентно (тройной прогон миграции), `PRAGMA integrity_check`=ok, `foreign_key_check` пусто, строки до v16 читаются как `meta=None` без исключений |

Доказательства FR-03 P0 (ожидаемое vs фактическое): `test_partial_fetch_against_canonical_is_refused`
параметризован (3-vs-2, 5-vs-4, 10-vs-9) на ОБОИХ путях (legacy и topics): при
неполной выборке `send_album`/`send_file` НЕ вызываются, задача не `succeeded`,
причина точная (`expected ids … fetched … missing [2]`). Topics-тест
`test_topics_two_destinations_each_get_full_verified_set`: каждая из двух
точек получает ПОЛНЫЙ проверенный набор `[[m1,m2,m3],[m1,m2,m3]]`.

## CI

- PR #2 run **49946081041** на SHA **`494cd64`** — **success** (оба job:
  «Python 3.12 backend», «Frontend logic (node)»). Предыдущие зелёные прогоны:
  49924508642 (`0c3eaee`), 49923749298 (`569a48e`).

## FINAL CORRECTNESS FIXES PASS (17.12.2026, HEAD кода `9a90fba`)

Исправления дефектов финального аудита (коммиты `19132e2`, `5e88e1d`,
`91a1ff7`, `9a90fba` — см. release-report).

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| `test_fr06_meta_merge.py` (A–E) | `19132e2` | Windows py3.12 | 6/6 EXIT=0 | — |
| Целевые: fr06_metadata + fr03_album_integrity + intake_recovery + migration_v16 + processor + topics + rules | `5e88e1d` | Windows | 97 зелёные | qa-artifacts/uk6.txt |
| Полный `pytest tests/ -q -rs` | `9a90fba` | Windows | **771 collected, EXIT=0** (769 pass + 2 skip POSIX-only) | qa-artifacts/full_f.txt |
| Полный `pytest tests/ -q -rs` | `9a90fba` | Docker Linux (`mp4linux-base`) | EXIT=0, все точки | — |
| `node --test` пофайлово: ui-logic / ui-ops / ui-posts | `9a90fba` | node 22 | 23/23, 23/23, **9/9** | — |
| `ruff check app/ app.py` | `9a90fba` | ruff | All checks passed | — |
| `test_migration_v16.py -v` | `9a90fba` | Windows | 4/4 (идемпотентность, integrity_check, foreign_key_check, pre-v16 meta=NULL) | — |
| `e2e_fr_completion.py --port 8097` | `91a1ff7`+fixture | Chromium fixture | **26/26 ok=true** (C7 60/60/60 ПОСЛЕДОВАТЕЛЬНОСТЯМИ, B5 три состояния + 360px) | qa-artifacts/e2e_pc8.json, pc_e2e_integrity6.json |
| `e2e_3141_reliability.py --port 8099` | `9a90fba` (после portability-правок) | Chromium fixture | **41/41 ok=true** | qa-artifacts/e2e_3141_final.json |
| `test_c7_witnesses.py` (10 негативных + baseline + слепая зона) | `9a90fba` | Windows | 12/12 | — |

Прирост тестов: +6 `test_fr06_meta_merge`, +17 `test_fr06_unknown_states`
(14 обязательных сценариев через реальный JSON API + processor safe-refusal +
backwards-compat), +12 `test_c7_witnesses` = 736 → **771**.

Негативные тесты C7 (каждый ОБЯЗАН ломать проверку — и ломает): дубль sink,
пропуск sink, лишний sink, неверный порядок, неверный dest_channel, неверный
dest_topic, неверный mode, дубль HTTP-запроса, лишний post_id, пропавший
post_id. Отдельно доказано, что старое set-сравнение (`set()`+`sorted()`) НЕ
ловит ни дубли, ни порядок — новый компаратор ловит.

Отладочные прогон фазы B5 (D1–D6) на незакоммиченных правках доказательствами
не являются; финальные прогоны — только на зафиксированных SHA (таблица выше).

CI на финальном `f874d7b`: **run 50016276838 — GREEN, все три job'а**; логи
просмотрены: frontend — три отдельных шага (ui-logic 23/23, ui-ops 23/23,
ui-posts 9/9), browser-e2e — оба набора ok=true (JSON в артефакте), backend —
exit 0. Промежуточные красные прогоны объяснены: 50011103037 — только
ffmpeg отсутствовал на раннере; 50012241929 — только F_ticket_expiry на
lavfi-webm без Duration в заголовке (чин — mp4+faststart в `f874d7b`).
Ни один локальный прогон не выдаётся за CI.

## FINAL BLOCKER CLOSURE PASS (17.12.2026, HEAD кода `37ae1cb`)

Исправления оставшихся блокеров (коммиты `b82e817`, `376cf9c`, `344bb51`,
`37ae1cb` — см. release-report).

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| `test_fr06_meta_merge.py` (A–F fault injection + существующие) | `b82e817` | Windows py3.12 | 12/12 EXIT=0 | qa-artifacts/mm4.txt |
| `test_tri_state_priority.py` (8 комбинаций × 2 пути) + `test_fr06_unknown_states.py` + meta_merge | `376cf9c` | Windows | 39/39 EXIT=0 | qa-artifacts/tp4.txt |
| `test_c7_witnesses.py` (T1–T8 + существующие 12 + слепая зона) | `344bb51` | Windows | 21/21 EXIT=0 | — |
| `e2e_fr_completion.py --port 8931` (60-сек mp4-ассет CI-формата) | `37ae1cb` | Chromium fixture | **28/28 ok=true** (D1–D8 состояния FR-06 + смешанный кейс; C7 60/60/60 точными topic/reply_to, `violations=[]`) | qa-artifacts/e2e_c7mix.log |
| `e2e_3141_reliability.py --port 8932` | `37ae1cb` | Chromium fixture | **41/41 ok=true** | qa-artifacts/e2e_rel_fin.log |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `37ae1cb` | Windows | **796 collected, EXIT=0** (794 pass + 2 skip POSIX-only) | qa-artifacts/full1.txt, collect.txt |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `37ae1cb` | Docker Linux (`mp4linux-base`) | EXIT=0, все точки | qa-artifacts/full_linux2.txt |
| `node --test` пофайлово: ui-logic / ui-ops / ui-posts | `37ae1cb` | node 22 | 23/23, 23/23, 9/9 | — |
| `ruff check app/ app.py` | `37ae1cb` | ruff | All checks passed | — |
| CI (backend + frontend ×3 + browser-e2e) | `37ae1cb` | GitHub Actions | **GREEN run 50045162888**; первый attempt упал ТОЛЬКО на infra раннера (packages.microsoft.com 403 в apt внутри playwright --with-deps, exit 100 — не код), rerun --failed → все три success; логи просмотрены построчно | qa-artifacts/ci_37ae1cb.log, e2e-reports artifact |

Прирост тестов: +6 atomicity fault-injection (A–F, `FlakyConn`), +10
tri-state приоритета (8 комбинаций + send-invariant + control), +9 C7
destination/topic (T1–T8 + расширенная слепая зона) = 771 → **796**.

Ключевые негативные доказательства этого pass:
- P0: сбой на вставке 2-го элемента / `file_names_l` / перенумерации /
  rebuild — ноль частичных записей; commit самого IntakeErrorStore НЕ
  утаскивает частичный альбом (тест D — точная продакшн-последовательность
  на одном соединении); чужая открытая транзакция вызывачика выживает.
- P1 tri-state: доказанное нарушение (тип/keyword) при неизвестных полях —
  INCOMPATIBLE на обоих путях; UNKNOWN при полном отсутствии метаданных +
  файловом фильтре сохранён (нельзя «доказать» нарушение по данным, которых
  нет); frontend бьет по backend `state`; смешанный кейс в реальном UI (D7).
- P1 C7: неожиданный topic при ожидаемом `None` (HTTP и sink), отсутствие
  ожидаемого topic, HTTP-верен/sink-неверен — все ломают проверку; opt-out
  только явным пропуском `expected_topic`.

Документационный коммит этого pass идёт ПОСЛЕ CI-прогона на `37ae1cb`
(см. порядок в release-report); его собственный CI-прогон на новом HEAD
фиксируется в описании PR #2.

## FINAL TRANSACTION OWNERSHIP PASS (17.12.2026, HEAD кода `3792278`)

Независимая проверка SAVEPOINT-прохода нашла два нарушения ВЛАДЕНИЯ
транзакцией — оба воспроизведены до правки (скрипт репро: in_transaction
переключался в False после успешного capture внутри чужой транзакции, и
чужая pending-запись становилась видимой второму соединению):

1. `capture_album()` завершался ГЛОБАЛЬНЫМ `conn.commit()` после RELEASE —
   внутри чужой транзакции savepoint вложенный, RELEASE лишь сливает его,
   а хвостовой глобальный commit фиксировал ТРАНЗАКЦИЮ ВЫЗЫВАЧА.
   Fallback-`conn.rollback()` при сбое cleanup уничтожал бы чужую
   транзакцию.
2. `IntakeErrorStore.record()` делал глобальный `commit()` — журнал
   ошибок мог зафиксировать чужую pending-транзакцию на общем
   thread-соединении.

Решение: `app/core/tx.py::AtomicOp` — один savepoint на операцию, НИГДЕ
глобального commit/rollback. Верхнеуровневый RELEASE коммитит операцию
(семантика старого commit() на чистом соединении — все продакшн-вызовы);
вложенный RELEASE оставляет транзакцию вызывачика открытой. Сбой cleanup =
chained RuntimeError «connection must not be reused», НИКОГДА не global
rollback. Контракт record(): на чистом соединении запись немедленно
долговечна (как раньше); внутри чужой транзакции она ПРИСОЕДИНЯЕТСЯ к ней
(коммит/rollback — решение вызывачика) — независимая долговечность
потребовала бы второго writer-соединения с риском SQLITE_BUSY против
write-lock вызывачика; осознанно не выбрано.

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| `test_transaction_ownership.py` (A–K2: 14 тестов, реальный SQLite, проверка через ВТОРОЕ соединение) | `3792278` | Windows py3.12 | 14/14 EXIT=0 | qa-artifacts/own2.txt |
| Регресс: meta_merge + intake_errors + intake_recovery + fr03 | `3792278` | Windows | 69/69 EXIT=0 | — |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `3792278` | Windows | **810 collected, EXIT=0** (808 pass + 2 skip POSIX-only) | qa-artifacts/own_full.txt, own_collect.txt |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `3792278` | Docker Linux | EXIT=0 | qa-artifacts/own_linux.txt |
| `node --test` пофайлово | `3792278` | node 22 | 23/23, 23/23, 9/9 | — |
| `ruff check app/ app.py` | `3792278` | ruff | All checks passed | — |
| `e2e_fr_completion.py --port 8941` | `3792278` | Chromium fixture | **28/28 ok=true** (C7 60/60/60, `violations=[]`) | qa-artifacts/e2e_own.log |
| `e2e_3141_reliability.py --port 8942` | `3792278` | Chromium fixture | **41/41 ok=true** | qa-artifacts/e2e_own_rel.log |
| CI (backend + frontend ×3 + browser-e2e) | `3792278` | GitHub Actions | **GREEN run 50137406585, все 3 job'а с первого attempt**; логи просмотрены: ruff «All checks passed!», pytest [100%] без единого F, node 23+23+9, FR E2E ok=true (D7/C7b в логе), REL E2E ok=true | qa-artifacts/ci_3792278.log, e2e-reports artifact |

Прирост тестов: +14 ownership (A, B, C, D, E, E2, F, F2, G, H, I, J, K, K2)
= 796 → **810**.

Ключевые доказательства владения (каждый — через НЕЗАВИСИМОЕ второе
соединение): успешный capture внутри чужой транзакции оставляет её
открытой и невидимой снаружи (B); коммит вызывачика фиксирует обе
операции (C); сбой capture откатывает только своё, чужая работа живёт и
её коммит/rollback — дело вызывачика (D, G, H); `record()` не делает
неожиданного глобального коммита (E) и немедленно долговечен на чистом
соединении (E2); продакшн-последовательность `_flush_album` → capture
failed → `record()` безопасна в ОБОИХ режимах (F, F2); сбой самого
cleanup savepoint'а поднимает chained RuntimeError и ГЛОБАЛЬНЫЙ rollback
не вызывается ни разу (spy в FlakyConn, I); повторная операция после
сбоя восстановима (J); вложенные и одноимённые savepoint'ы не
конфликтуют (K, K2).

Документационный коммит этого прохода идёт ПОСЛЕ CI-прогона на `3792278`;
его собственный CI на новом HEAD фиксируется в описании PR #2.

## FINAL SQLITE CONNECTION INVALIDATION PASS (18.12.2026, код `d8b5e54`)

Дефект (воспроизведён ДО правки реальным ThreadLocalConnection):
предыдущий pass лишь ОБЪЯВЛЯЛ «connection must not be reused» в тексте
RuntimeError — registry продолжал отдавать тот же объект (S2: «registry
still holds broken conn: True», следующий запрос УСПЕШНО работал).
Отдельный непокрытый дефект (S3): сбой RELEASE на УСПЕШНОМ пути уходил
из `with` сырым OperationalError — без диагностики, savepoint оставался
открытым, состояние commit неизвестно, соединение незаметно продолжало
обслуживать запросы.

Исправление: `ThreadLocalConnection.current_connection()` /
`invalidate_current(reason, expected=)` / `is_poisoned()`; `AtomicOp`
перевёл все шесть комбинаций (успех/ошибка × ROLLBACK TO/RELEASE) на
реальную инвалидацию: объект удалён из registry НАВСЕГДА, записан в
`_poisoned`, закрыт — даже устаревшие прямые ссылки падают громко
(`sqlite3.ProgrammingError`). Исходное исключение НИКОГДА не заменяется:
диагностика — атрибут `tgv_savepoint_cleanup_error` + `__notes__` +
лог причины. После сбоя ROLLBACK TO RELEASE намеренно НЕ выполняется
(release после провалившегося rollback мог бы закоммитить частичный
мусор). Закрытие отбрасывает незакоммиченное состояние — документированная
осознанная жертва: после сбоя cleanup состояние неизвестно, и утверждать
«чужая транзакция выжила» было бы ложью (это НЕ запрещённый global-rollback
fallback: healthy-соединение не трогается, чужие потоки не затрагиваются).

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| Repro дефектов S1–S4 (до правки) | `f092615` | Windows | S2: registry держал битый коннект; S3: сырой сбой RELEASE, savepoint открыт, коннект снова в строю | — |
| `test_connection_invalidation.py` I1–I7 + fault injection (классы OperationalError/InterfaceError/synthetic; сбой close) | `d8b5e54` | Windows | 14/14 EXIT=0 | qa-artifacts/inval4.txt |
| `test_transaction_ownership.py` A–K2 (тест I переписан: оригинал не заменяется) | `d8b5e54` | Windows | 14/14 EXIT=0 | — |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `d8b5e54` | Windows | **824 collected, EXIT=0** | qa-artifacts/inval_full.txt |
| Полный pytest | `d8b5e54` | Docker Linux | EXIT=0 | qa-artifacts/inval_linux.txt |
| `node --test` ×3 файла | `d8b5e54` | node 22 | 23/23, 23/23, 9/9 | — |
| `ruff check app/ app.py` | `d8b5e54` | ruff | All checks passed | — |
| `e2e_fr_completion.py --port 8943` | `d8b5e54` | Chromium fixture | **28/28 ok=true** (`violations=[]`) | qa-artifacts/e2e_inval.log |
| `e2e_3141_reliability.py --port 8944` | `d8b5e54` | Chromium fixture | **41/41 ok=true** | qa-artifacts/e2e_inval_rel.log |
| CI (backend + frontend ×3 + browser-e2e) | `d8b5e54` | GitHub Actions | **GREEN run 50223268909, 3/3 с первого attempt**; логи: ruff «All checks passed!», pytest [100%], node 23+23+9, FR ok=true, REL ok=true, `violations=[]` | qa-artifacts/ci_d8b5e54.log |

Прирост тестов: 810 → **824** (+14 invalidation: I1 rollback-failure,
I2 release-cleanup-failure, I3 success-path release-failure, I4 stale
references, I5 два потока, I6 нормальный cleanup, I7 повторная
инвалидация, + 2×3 параметризованных класса исключений, + close-failure).

Ключевые реальные доказательства (не spy-счётчики): registry-членство,
identity нового соединения после инвалидации, `sqlite3.ProgrammingError`
на устаревшей прямой ссылке (соединение ДЕЙСТВИТЕЛЬНО закрыто), видимость
данных через НЕЗАВИСИМОЕ второе соединение (BASE долговечен,
UNCOMMITTED/OP/CALLER отброшены и это заявлено честно), живой второй
поток во время инвалидации первого, настоящий `PostStore` на wrapper'e
продолжает работать после инвалидации (I4).

Аудит call sites (Этап G): все Store хранят ЕДИНЫЙ wrapper `db_conn`
(app.py:103), raw-соединений в полях Store нет ни одного — ни один store
не может продолжить работу на инвалидированном объекте; следующий запрос
через wrapper всегда получает новый. `capture_single()` не менялся
(known-limitations #19).

Документационный коммит этого прохода идёт ПОСЛЕ CI-прогона на `d8b5e54`;
его собственный CI на новом HEAD фиксируется в описании PR #2.

## FINAL CONNECTION INVALIDATION HARDENING PASS (18.12.2026, код `afe71c0`)

Три замечания аудита invalidation-прохода + lifecycle-щель (узкий
hardening, без переписывания архитектуры):

1. **Старый тест I нарушал собственный контракт** — после проваленного
   cleanup продолжал выполнять business-операции на том же bare
   соединении и утверждать `conn.in_transaction == 1`. Разделён на
   `test_i1_bare_cleanup_failure_forbids_reuse` (отдельное соединение;
   оригинальное исключение + `tgv_savepoint_cleanup_error` + note +
   ноль global rollback; НОЛЬ использования после сбоя — ни SQL, ни
   commit/rollback, ни store-операций; видимость только через второе
   соединение; безопасный teardown) и
   `test_i2_normal_cleanup_keeps_caller_transaction` (отдельное
   соединение; чистый cleanup: оригинал, внешняя транзакция выжила
   открытой, следующая операция работает, независимая видимость).
2. **Честный контракт close() — State A / State B** (разные гарантии:
   отказ от повторного использования ≠ физическое закрытие ≠ блокировка
   старых ссылок). State A (close УСПЕШЕН): объект вне registry, wrapper
   выдаёт новый, устаревшие raw-ссылки мертвы (`ProgrammingError`).
   State B (close УПАЛ): registry-изоляция и «wrapper никогда не выдаст»
   по-прежнему гарантированы; close-failure считается
   (`close_failure_count()`) и логируется; ссылка ВНЕ lifecycle может
   физически продолжать работать — тест D3 доказывает именно это
   ограничение, а не маскирует его. Production Store хранят ни одной
   raw-ссылки (единый wrapper, app.py:103) — риск State B ограничен
   гипотетическими внешними держателями; задокументировано. Иерархия
   ошибок сохранена (D4: оба сценария — error-path и success-path
   RELEASE failure): оригинал первичен, cleanup в
   `tgv_savepoint_cleanup_error`, close-failure ни один не заменяет.
   Notes в AtomicOp переформулированы: «INVALIDATED = retired from its
   lifecycle and removed from the registry», без заявления о физическом
   закрытии. D5: после cleanup failure никаких заявлений о судьбе внешней
   транзакции — только факт видимости через независимое соединение
   (ничего долговечного не произошло).
3. **`_poisoned` был неограниченным списком** (потенциальная утечка).
   Теперь `deque(maxlen=_POISON_HISTORY=64)` из `(conn, closed_ok)`:
   `sqlite3.Connection` НЕ поддерживает weak references (проверено
   CPython: "cannot create weak reference"), поэтому bounded strong refs
   + identity-сравнение — единственный безопасный механизм; удерживаемый
   объект физически жив, поэтому его id() никогда не переиспользуется
   новым соединением. `is_poisoned()` — ЯВНО
   ограниченная ДИАГНОСТИЧЕСКАЯ летопись, НЕ механизм защиты (защита —
   registry removal + close). Tест E2: 2000 invalidation → размер
   плоский (64). E3: вытеснение записи НИКОГДА не возвращает объект в
   registry. E1: identity не даёт ложных срабатываний.
4. **Shutdown lifecycle**: `_conn()` после `close()` бросает RuntimeError
   («no new connections are created after shutdown») вместо тихого
   создания новых соединений; `close()` идемпотентен; проверка и очистка
   под `_lock` — конкурентный `_conn()` либо захвачен shutdown'ом (и
   закрыт им), либо видит `_closed` и бросает; ни одно окно не течёт.
   Production shutdown НЕ вызывает close() (аудит app.py) — поведение
   прода не изменилось.

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| I1/I2 + D1–D5 + E1–E3 + S1–S4 (новых 14) | `afe71c0` | Windows | 25/25 в файле invalidation + 15/15 ownership, EXIT=0 | qa-artifacts/hard1.txt |
| S4 стабильность (конкурентный churn vs close) | `afe71c0` | Windows | 5/5 прогонов EXIT=0 | — |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `afe71c0` | Windows | **836 collected, EXIT=0** | qa-artifacts/hard_full.txt |
| Полный pytest | `afe71c0` | Docker Linux | EXIT=0 | qa-artifacts/hard_linux.txt |
| `node --test` ×3 файла | `afe71c0` | node 22 | 23/23, 23/23, 9/9 | — |
| `ruff check app/ app.py` | `afe71c0` | ruff | All checks passed | — |
| `e2e_fr_completion.py --port 8945` | `afe71c0` | Chromium fixture | **28/28 ok=true** (`violations=[]`, C7 60/60/60) | qa-artifacts/e2e_hard.log |
| `e2e_3141_reliability.py --port 8946` | `afe71c0` | Chromium fixture | **41/41 ok=true** | qa-artifacts/e2e_hard_rel.log |
| CI (backend + frontend ×3 + browser-e2e) | `afe71c0` | GitHub Actions | **GREEN run 50251607106, 3/3 с первого attempt**; логи: ruff «All checks passed!», pytest [100%], node 23+23+9 fail 0, FR ok=true, REL ok=true, `violations=[]` | qa-artifacts/ci_afe71c0.log |

Прирост тестов: 824 → **836** (+14: I1, I2, D1–D5, E1–E3, S1–S4; старый
тест I заменён парой I1/I2).

Документационный коммит этого прохода идёт ПОСЛЕ CI-прогона на `afe71c0`;
его собственный CI на новом HEAD фиксируется в описании PR #2.

## FINAL SQLITE RETIREMENT & SHUTDOWN RACE CLOSURE (18.12.2026, код `91a3a09`)

Два замечания аудита; оба Defect ЭMPIРИЧЕСКИ воспроизведены до правки
(реальный `ThreadLocalConnection`, временные скрипты) и оба доказаны
закрытыми после:

1. **P1 — retention failed-close объектов**: bounded-летопись `_poisoned`
   хранила СИЛЬНЫЕ ссылки на объекты с упавшим `close()` (воспроизведено:
   `64/74` удержаны после gc при `close_failure_count=74`). Так как
   `sqlite3.Connection` не поддерживает weakrefs (проверено CPython),
   летопись РАСЩЕПЛЕНА: `_poisoned` держит ТОЛЬКО State-A (успешно
   закрытые, безвредные) объекты для точной identity-диагностики;
   State-B живёт ИСКЛЮЧИТЕЛЬНО метаданными `(token, tid, reason,
   close_ok)` в bounded `_retirements` — монотонные токены, ноль
   ссылок на объекты, ноль опасности переиспользования `id()`.
2. **P2 — гонка shutdown**: `close()` возвращался, пока физический close
   in-flight инвалидации ещё шёл (воспроизведено: `close() returned
   BEFORE physical close finished: True` при блокирующем close).
   `close()` теперь **lifecycle-барьер**: in-flight close считаются под
   общим `Condition`-локом до snapshot'а registry; физические close
   ВСЕГДА вне лока; `close()` ждёт drain (`wait_for`, ограниченные
   30 с) и по таймауту логирует честное предупреждение вместо висения
   или лжи.
3. **Скрытый бонус-находка этого прохода**: `log.exception`/передача
   объекта исключения в `log.error("%r", exc)` кладёт ИСКЛЮЧЕНИЕ (или
   exc_info) в `record.args` — любой handler, удерживающий запись,
   пинит traceback-кадры и все locals пути close (реальный production-
   риск для in-memory handlers, не только pytest). Замены:
   предформатированная `%r`-СТРОКА (`repr(exc)`), stage-теги
   `[stage=invalidation]`/`[stage=shutdown]`, единый счётчик
   `close_failure_count()`. `is_poisoned()` — семантика State-A окна
   (production-вызовов нет — аудит; задокументировано, см.
   known-limitations #24–#29).
4. **Честная граница доказательств**: настоящий сбой `close()` у
   здорового `sqlite3.Connection` недетерминируем — НЕ имитируем и не
   выдаём за реальное поведение (тест D8 фиксирует это буквально).
   State-B доказательства (не-retention через weakref+gc, счётчик,
   лог, барьер) — синтетический delegate `BlockingClose` (D7/D9/S5–S9),
   помечен как синтетический; на реальном объекте доказан State-A путь.
   Ресурс-релиз доказан weakref+gc на wrapper-Delegate (единственном
   Объекте, чьё удержание мы контролируем), не длиной deque'а.

Новые тесты (+9, 836 → **845**): D6 State-A contract; D7 State-B
не-retention (weakref+gc; внутреннее raw-соединение честно НЕ
заявлено закрытым и освобождается явно — без утечки); D8 честное
ограничение реального sqlite; D9 churn 200 циклов (100 fail / 100 ok):
все failed-объекты освобождены, `_poisoned`/`_retirements` bounded (64),
новых объектов `is_poisoned` не ложно срабатывает; S5 shutdown ЖДЁТ
in-flight инвалидации (Event-синхронизация, не sleep-as-sync;
порядок событий доказан); S6 shutdown выигрывает гонку (нет
воскрешения, нет нового соединения); S7 упавший close во время
shutdown посчитан и НЕ заменяет оригинальную ошибку AtomicOp;
S8 конкурентные `close()` ×4 — без deadlock/двойных побочных эффектов;
S9 повторная инвалидация — безопасный no-op (один физический close,
летопись не повреждена).

Синхронизационный контракт `close()` (обновлённый docstring db.py):
возврат `close()` ⇒ registry пуст, `_inflight==0` (или честный warning
по таймауту), ни один запущенный ранее физический close не «бежит»
неучтённо; повторные инвалидации/`_conn()` после shutdown — no-op или
RuntimeError.

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| Repro P1 (retention) и P2 (гонка) ДО правки | до `91a3a09` | Windows | оба дефекта подтверждены (64/74; close-before-finish=True) | временные скрипты |
| Целевой: invalidation (36) + ownership (15) | `91a3a09` | Windows | EXIT=0, все зелёные | qa-artifacts/race4.txt |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `91a3a09` | Windows | **845 collected, EXIT=0** | qa-artifacts/full_race_win.txt |
| Полный pytest | `91a3a09` | Docker Linux | [100%], EXIT=0 (845) | — |
| `node --test` ×3 файла | `91a3a09` | node | 23/23, 23/23, 9/9, fail 0 | qa-artifacts/node_race*.txt |
| `ruff check app/ app.py` | `91a3a09` | ruff | All checks passed | — |
| `e2e_fr_completion.py --port 8913` | `91a3a09` | Chromium fixture | **ok=true, violations=[]**, C7 60/60/60/60 | qa-artifacts/e2e_fr_race.txt |
| `e2e_3141_reliability.py --port 8914` | `91a3a09` | Chromium fixture | **ok=true, 41/41, failed=[]** | qa-artifacts/e2e_3141_race.txt |
| CI (backend + frontend + browser-e2e) | `91a3a09` | GitHub Actions | **GREEN run 50289749694, 3/3**; ruff «All checks passed!», E2E-логи ok | qa-artifacts/ci_91a3a09.log |

Документационный коммит этого прохода идёт ПОСЛЕ CI-прогона на `91a3a09`;
его собственный CI на новом HEAD фиксируется в описании PR #2 (без ложных
циклических ссылок).

## FINAL ATOMICOP LOGGING & THREAD-LOCAL TEST CORRECTION (18.12.2026, код `2aed3ed`)

Три замечания независимой проверки Pass M (Pass N).

### 1. Logging-контракт `AtomicOp` (`app/core/tx.py`)

Полный аудит logging-вызовов файла нашёл ТРИ небезопасных пути
(в отличие от уже исправленного `db.py`):

| Было | Стало |
|---|---|
| `_LOG.error("AtomicOp %s: %s: %r", name, what, cleanup_exc)` — объект исключения в `record.args` | `_LOG.error("AtomicOp %s: %s: %s", name, what, repr(cleanup_exc))` — только строка |
| `_LOG.exception("connection invalidation itself failed")` — неявный `exc_info` | `_LOG.error("[stage=invalidation] connection invalidation itself failed: %s", repr(inv_exc))` |
| `_LOG.debug("could not attach cleanup diagnostics", exc_info=True)` | `_LOG.debug("could not attach cleanup diagnostics to the operation error: %s", repr(diag_exc))`; ветка больше не `pragma: no cover` — она теперь покрыта тестом |

Диагностика не потеряна: все причины видны в тексте записей; исходная
ошибка AtomicOp и `tgv_savepoint_cleanup_error` не изменились.
Автоматический поиск по `tx.py`: `logger.exception` — 0,
`exc_info=` — 0, передача exception-объектов в аргументы logger — 0
(остались только `repr()`-строки). Проверка `db.py`: Pass M не
регрессировал (`repr(exc)` на месте, `exc_info` нигде).

**LogRecord retention-тесты** (новые, +2; собственный удерживающий
`RetainingHandler`, не caplog): для КАЖДОЙ сохранённой записи —
`record.exc_info is None`, в `record.args` нет `BaseException` и нет
`types.TracebackType`; при этом текст содержит причину cleanup,
факт сбоя инвалидации и её repr. Сценарий 1: оригинальная ошибка +
провальный cleanup + падающая `invalidate_current()` (instance-
override через `object.__setattr__` — `ThreadLocalConnection.__setattr__`
перенаправляет неизвестные атрибуты на соединение, обычное присваивание
не «прилипает»). Сценарий 2: ветка сбоя attaches-diagnostics
детерминированно через тип-исключение с property без setter (обнаружение:
`__slots__ = ()` НЕ блокирует присваивание атрибутов BaseException-
экземплярам — проверено на CPython 3.12). Уровень логгера в тестах
выставляется явно (`setLevel(DEBUG)`) — иначе DEBUG-запись не
создаётся до handler'а.

### 2. Thread-local изоляция S5/S7 (исправлено)

Старые S5/S7 брали raw-соединение ОСНОВНОГО потока и регистрировали
его обёртку в registry WORKER-потока: один физический
`sqlite3.Connection` с двумя lifecycle-записями — доказательство гонки
некорректно и допускало двойное закрытие одного объекта. Теперь:
worker сам вызывает `tl._conn()` и получает СОБСТВЕННОЕ raw-
соединение (явная проверка `worker_raw is not main_raw`), обёртывает
его delegate'ом, регистрирует только в своей registry-записи и
инвалидирует там; соединение основного потока через потоки не
пересыпается; каждый объект живёт только в записи своего владельца.
В S5 дополнительно доказано: запись удалена из registry ДО physical
close (флаг, снятый внутри close() в потоке worker'а), после barrier
worker raw физически закрыт (устаревшая ссылка → `ProgrammingError`),
после shutdown новый соединение не создаётся.

### 3. Гонка в assertions S5/S7 (исправлено)

Старое доказательство порядка опиралось на append в список ПОСЛЕ
возврата `invalidate_current()`, но `_inflight` уменьшается и
Condition уведомляются ВНУТРИ lifecycle — раньше этого append. Тест
мог бы увидеть обратный порядок при исправном барьере. Новое
доказательство — против ФИЗИЧЕСКОГО close и точки ожидания:
- Events внутри `close()`: `close_started` / `close_finished` / гейт;
- test-only обёртка `tl._cv.wait_for` ТОГО ЖЕ экземпляра (без
  production-hook): фиксирует вход shutdown в `wait_for()` и
  записывает, что physical close уже ЗАВЕРШЁН в момент возврата wait;
- пока гейт закрыт: shutdown достиг wait_for, не вернулся,
  `close_finished` не выставлен; после открытия гейта: barrier
  пропускает.
`sleep()` — только как защита от зависания не используется как
синхронизация; `is_alive()` проверяется ПОСЛЕ подтверждения входа в
wait_for.

### Результаты

| Проверка | SHA | Платформа | Результат | Артефакт |
|---|---|---|---|---|
| LogRecord retention ×2 + новые S5/S7 + весь файл invalidation (38) + ownership (15) | `2aed3ed` | Windows | EXIT=0, все зелёные | qa-artifacts/logtest5.txt |
| Полный `pytest tests/ --ignore=tests/e2e -q` | `2aed3ed` | Windows | **847 collected, EXIT=0** | qa-artifacts/txfix_full_win.txt |
| Полный pytest | `2aed3ed` | Docker Linux | [100%], EXIT=0 (847) | — |
| `node --test` ×3 файла | `2aed3ed` | node | 23/23, 23/23, 9/9, fail 0 | qa-artifacts/n1–n3.txt |
| `ruff check app/ app.py` | `2aed3ed` | ruff | All checks passed | — |
| `e2e_fr_completion.py --port 8915` | `2aed3ed` | Chromium fixture | **ok=true, 28/28, violations=[], C7 60/60/60/60** | qa-artifacts/e2e_fr_txfix.txt |
| `e2e_3141_reliability.py --port 8916` | `2aed3ed` | Chromium fixture | **ok=true, 41/41, failed=[]** | qa-artifacts/e2e_3141_txfix.txt |
| CI (backend + frontend + browser-e2e) | `2aed3ed` | GitHub Actions | **GREEN run 50302485389, 3/3**; ruff «All checks passed!», pytest [100%], FR ok=true `violations=[]`, REL ok=true, node fail 0 ×3 | qa-artifacts/ci_2aed3ed.log |

Прирост тестов: 845 → **847** (+2 LogRecord retention).
Одно замечание честности: в одном комбинированном прогоне существующий
S4 (`test_s4_concurrent_conn_and_close`) однажды упал с `MemoryError`
(разовое давление памяти среды: изолированно 3/3 EXIT=0, комбинированный
повторный прогон 51/51 EXIT=0, полный прогон 847 EXIT=0) — не дефект
кода, зафиксировано как наблюдение.

Документационный коммит этого прохода идёт ПОСЛЕ CI-прогона на `2aed3ed`;
его собственный CI на новом HEAD фиксируется в описании PR #2 (без ложных
циклических ссылок).
