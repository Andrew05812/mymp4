# Release report — MYMP4 3.15.0 (ветка feat/product-completion, НЕ развёрнута)

Дата: 16.12.2026, актуализировано 18.12.2026 (FINAL ATOMICOP LOGGING &
THREAD-LOCAL TEST CORRECTION pass).
Prod: 3.14.3 @16e2579 (неизменён, деплоя 3.15.0 нет). Версия ветки 3.15.0
(schema v16). Деплой — только после явного одобрения владельца.

## Состав релиза

Коммиты `df517f8`…`ee8c5a3` — продукт 3.15.0 (FR-01…FR-11, schema v14/v15/v16);
`46bcd03`…`0c3eaee` — correctness pass; `f4140b0`…`3657c39` — FINAL DATA
INTEGRITY PASS; `19132e2`…`3a62c92` — FINAL CORRECTNESS FIXES pass;
`b82e817`…`3757a0f` — FINAL BLOCKER CLOSURE pass;
`3792278` — FINAL TRANSACTION OWNERSHIP pass;
`d8b5e54` — FINAL SQLITE CONNECTION INVALIDATION pass;
`afe71c0`…`4752ed4` — FINAL CONNECTION INVALIDATION HARDENING pass;
`91a3a09`…`82868a7` — FINAL SQLITE RETIREMENT & SHUTDOWN RACE CLOSURE
pass;
**`2aed3ed` — FINAL ATOMICOP LOGGING & THREAD-LOCAL TEST CORRECTION
PASS (этот отчёт)**:

- `2aed3ed` — **ATOMICOP LOGGING & thread-local test correction** (три
  замечания независимой проверки Pass M): (1) все три небезопасных
  logging-пути `tx.py` переведены на предформатированные строки (ни
  exception-объектов, ни exc_info в LogRecord — удерживающий handler
  больше не пинит traceback-кадры), доказано собственным retention-
  handler-тестом ×2; (2) S5/S7 перестроены: каждое физическое
  соединение создаётся своим потоком (`worker_raw is not main_raw`),
  соединение основного потока больше не живёт в registry воркера;
  (3) барьер S5/S7 доказывается против ФИЗИЧЕСКОГО close и точки
  входа в `wait_for` (test-only обёртка), а не против гонящего
  append после lifecycle. Тесты 845 → 847. Детали: test-evidence.md.

Предыдущий pass `91a3a09` — **RETIREMENT & SHUTDOWN RACE closure**
(два замечания аудита,
  оба воспроизведены до правки): (1) failed-close объекты больше НЕ
  удерживаются нигде — `_poisoned` хранит только State-A (успешно
  закрытые), State-B живёт метаданными `(token, tid, reason, close_ok)`
  в bounded `_retirements`; (2) `close()` — lifecycle-барьер: ждёт
  drain in-flight физических close (Condition-счётчик, ограниченные
  30 с) вместо возврата «в пустоте»; бонус: лог-записи больше не
  держат exception/traceback (pre-formatted `%r`-строка). Детали:
  test-evidence.md, known-limitations #24–#29.
- Предыдущий pass `afe71c0` — **HARDENING invalidation-механизма**
  (три замечания аудита + lifecycle-щель): (1) старый тест I нарушал
  собственный контракт
  (продолжал работать на bare-соединении после запрещённого к
  использованию cleanup failure) — разделён на I1 (ноль использования
  после сбоя, видимость только через второе соединение) и I2 (отдельное
  доказательство нормального cleanup); (2) честный контракт close():
  State A (close УСПЕШЕН — registry-изоляция + физическое закрытие +
  блокировка raw-ссылок `ProgrammingError`) и State B (close УПАЛ —
  registry-изоляция гарантирована, `close_failure_count()` диагностирует,
  но ссылка ВНЕ lifecycle может работать — D3 доказывает именно это
  ограничение; production хранит ни одной raw-ссылки, риск локализован);
  иерархия ошибок сохранена (D4), notes больше не заявляют физическое
  закрытие; (3) `_poisoned` — bounded `deque(maxlen=64)` вместо
  бесконечного списка (weak refs к `sqlite3.Connection` не поддерживаются
  — проверено; bounded strong refs + identity); (4) shutdown: `_conn()`
  после `close()` бросает RuntimeError (конкурентно безопасный детермин-
  ированный исход, S4), `close()` идемпотентен. Тесты +14 (I1, I2, D1–D5,
  E1–E3, S1–S4).

Ранее (без изменений в этом pass): INVALIDATION — `d8b5e54`:

- `d8b5e54` — **P0 инвалидация соединения**: предыдущий pass лишь
  ОБЪЯВЛЯЛ «connection must not be reused» в тексте ошибки, но registry
  ThreadLocalConnection продолжал выдавать тот же объект (воспроизведено:
  после проваленного ROLLBACK TO registry-запись выжила, следующий запрос
  успешно работал на ней). Отдельный непокрытый дефект: сбой RELEASE на
  УСПЕШНОМ пути уходил из `with` сырой ошибкой — savepoint открыт,
  состояние commit неизвестно, соединение незаметно продолжало работать.
  Решение: `invalidate_current(reason, expected=)` — объект удалён из
  registry НАВСЕГДА, записан в `_poisoned`, причина залогирована,
  соединение ЗАКРЫТО (единственная жёсткая гарантия: устаревшие прямые
  ссылки падают `sqlite3.ProgrammingError`). Все шесть комбинаций
  AtomicOp: ошибка+чистый cleanup → оригинал, коннект пригоден; ошибка+
  сбой cleanup → оригинал с диагностикой `tgv_savepoint_cleanup_error` +
  `__notes__` (никогда не заменяется), RELEASE после проваленного
  rollback НЕattempt'ится (мог бы закоммитить частичный мусор),
  инвалидация; успех+сбой RELEASE → RuntimeError «cannot be confirmed»
  (ложных заявлений о долговечности/rollback нет), инвалидация. Закрытие
  отбрасывает незакоммиченное состояние — dokumentированная осознанная
  жертва (после сбоя cleanup состояние неизвестно); это НЕ global-rollback
  fallback. Identity-проверка `expected=`: сбой на одном соединении никогда
  не инвалидирует другое; идемпотентно; ошибка close логируется и не
  скрывает оригинал; другие потоки не затрагиваются. Тесты I1–I7 +
  fault injection (Op/Interface/synthetic/close-failure): 14 новых,
  реальный lifecycle, независимое второе соединение, устаревшие ссылки,
  два потока, настоящий PostStore. Аудит: все Store хранят единый wrapper
  (app.py:103), raw-ссылок нет — инвалидация покрывает все store'ы.

Ранее (без изменений в этом pass): TRANSACTION OWNERSHIP — `3792278`:

- `3792278` — **P0 владение транзакциями**: независимая проверка
  SAVEPOINT-прохода нашла и воспроизвела два нарушения: (1) `capture_album()`
  завершался ГЛОБАЛЬНЫМ `conn.commit()` после RELEASE — внутри чужой
  транзакции savepoint вложенный, RELEASE лишь сливает его, а хвостовой
  глобальный commit фиксировал ЧУЖУЮ транзакцию вызывачика (доказано:
  `in_transaction` падал в False, pending-строка вызывачика становилась
  видимой второму соединению); fallback `conn.rollback()` при сбое cleanup
  уничтожал бы чужую транзакцию. (2) `IntakeErrorStore.record()` делал
  глобальный commit — мог зафиксировать чужую pending-транзакцию на общем
  thread-соединении. Решение: `app/core/tx.py::AtomicOp` — один savepoint
  на операцию, НИГДЕ глобального commit/rollback; верхнеуровневый RELEASE
  коммитит операцию (семантика старого commit() на чистом соединении —
  все продакшн-вызовы), вложенный RELEASE оставляет транзакцию вызывачика
  открытой; сбой cleanup — chained RuntimeError «connection must not be
  reused», НИКОГДА global rollback. Контракт `record()`: на чистом
  соединении запись журнала немедленно долговечна (продакшн-путь — после
  отката savepoint'а сбоя); внутри чужой транзакции она ПРИСОЕДИНЯЕТСЯ к
  ней (коммит/rollback — решение вызывачика). Независимая долговечность
  внутри чужой транзакции потребовала бы второго writer-соединения с
  риском SQLITE_BUSY против write-lock вызывачика — осознанно не выбрано.
  Тесты A–K2 (14 шт., реальный SQLite, каждая проверка состояния — через
  НЕЗАВИСИМОЕ второе соединение): B — успешный capture не фиксирует чужую
  транзакцию (главный тест); C — коммит вызывачика фиксирует обе операции;
  D — сбой внутри чужой транзакции откатывает только своё; E/E2 — контракт
  журнала; F/F2 — продакшн-последовательность capture→record в обоих
  режимах; G/H — сбои file_names_l и meta_json; I — сбой cleanup savepoint'а
  поднимает chained ошибку и глобальный rollback НЕ вызывается (spy);
  J — восстановление соединения; K/K2 — вложенность и одноимённые
  savepoint'ы.

Ранее (без изменений в этом pass): FINAL BLOCKER CLOSURE —
`b82e817` SAVEPOINT-атомарность capture_album (fault-injection A–F),
`376cf9c` приоритет INCOMPATIBLE>UNKNOWN на обоих путях preview + frontend
по backend `state` + 8 комбинаций, `344bb51` C7 точные topic/reply_to
(T1–T8, включая ожидаемый None), `37ae1cb` E2E mixed-кейс D7/D8,
`3757a0f` docs.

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

## Проверки (HEAD кода `2aed3ed`)

- pytest Windows: **847 collected, EXIT=0** (845 pass + 2 skip POSIX-only:
  `test_startup_shutdown.py:244`, `test_telegram_resilience_20261212.py:180`).
  Прирост к 836: +9 (D6–D9, S5–S9) +2 (LogRecord retention).
- pytest Docker/Linux: EXIT=0, все точки зелёные (847).
- node: ui-logic 23/23, ui-ops 23/23, ui-posts 9/9 — все три файла
  исполняются и локально, и в CI.
- ruff `app/ app.py`: All checks passed.
- Browser E2E (fixture, Chromium): `e2e_fr_completion` **28/28, ok=true,
  `violations=[]`** (C7-свидетели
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
| Repro дефектов ownership (до правки: чужая txn фиксируется) | `3757a0f` | Windows | дефекты ПОДТВЕРЖДЕНЫ (in_transaction→False, чужая строка видима 2-му соединению) | — |
| `test_transaction_ownership.py` A–K2 (после AtomicOp) | `3792278` | Windows | 14/14, EXIT=0 | qa-artifacts/own2.txt |
| Полный pytest (810) + node ×3 + ruff + E2E 28/28 + 41/41 | `3792278` | Windows + Docker Linux | EXIT=0 везде | qa-artifacts/own_full.txt, own_linux.txt, e2e_own*.log |
| CI (backend + frontend ×3 + browser-e2e) | `3792278` | GitHub Actions | **GREEN, run 50137406585, с первого attempt**; логи просмотрены построчно | qa-artifacts/ci_3792278.log |
| Repro P1/P2 (retention + гонка) ДО правки | до `91a3a09` | Windows | оба дефекта подтверждены | временные скрипты |
| Целевой invalidation+ownership, полный pytest 845, node ×3, ruff, E2E 28/28 + 41/41 | `91a3a09` | Windows + Docker Linux | EXIT=0 везде | qa-artifacts/race4.txt, full_race_win.txt, e2e_*_race.txt |
| CI (backend + frontend + browser-e2e) | `91a3a09` | GitHub Actions | **GREEN, run 50289749694, 3/3**; ruff «All checks passed!», E2E ok | qa-artifacts/ci_91a3a09.log |
| Logging-retention ×2 + новые S5/S7, полный pytest 847, node ×3, ruff, E2E 28/28 + 41/41 | `2aed3ed` | Windows + Docker Linux | EXIT=0 везде | qa-artifacts/logtest5.txt, txfix_full_win.txt, e2e_*_txfix.txt |
| CI (backend + frontend + browser-e2e) | `2aed3ed` | GitHub Actions | **GREEN, run 50302485389, 3/3**; ruff «All checks passed!», pytest [100%], FR ok=true `violations=[]`, REL ok=true | qa-artifacts/ci_2aed3ed.log |

Первый запуск run 50045162888 упал ТОЛЬКО на инфраструктуре раннера
(`packages.microsoft.com` 403 при apt-обновлении внутри `playwright
--with-deps`, exit 100 — не код проекта); `gh run rerun --failed` — все
три job'а success. Промежуточные прогоны отладки (D7 на незакоммиченных
правках) доказательствами не являются.

## Треки статусов (честно)

| Трек | Статус |
|---|---|
| IMPLEMENTATION | DONE (AtomicOp logging-контракт + thread-local изоляция и race-free барьерные assertions в этом pass) |
| AUTOMATED_TESTS | DONE (847 pytest ×2 платформы + 55 node ×3 файла + ruff clean) |
| E2E_ACCEPTANCE | PASS (fixture-браузер: 28/28 + 41/41, оба набора в CI) / NOT_TESTED (prod, real TG, Android) |
| REAL_TELEGRAM_ACCEPTANCE | BLOCKED_OWNER (двухаккаунтный сценарий готов) |
| ANDROID_ACCEPTANCE | BLOCKED_OWNER (нужно реальное устройство) |
| PRODUCTION_ACCEPTANCE | NOT_TESTED (ветка не развёрнута; разрешения нет) |
| CI | **GREEN run 50302485389 на коде `2aed3ed`** (3/3; ruff «All checks passed!», pytest [100%], FR ok=true `violations=[]`, REL ok=true). Предыдущие: 50291341221 GREEN `82868a7`, 50289749694 GREEN `91a3a09`, 50252756503 GREEN `4752ed4`, 50251607106 GREEN `afe71c0` |

ША-разделение (без ложных циклических ссылок): реализация этого pass
проверена на `2aed3ed`; CI run 50302485389 подтверждает именно `2aed3ed`;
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
---

## 3.15.3 — партия owner-UI дефектов (24.12.2026)

**Коммиты**: `d31ed94` (feat: вся партия) + `f146119` (test(e2e): адаптация).
**CI**: run **51449336814** GREEN 3/3 на `f146119` (ruff «All checks passed!»,
backend success, node 3 файла fail=0, Browser E2E: FR `ok:true` 28/28 +
reliability `ok:true` все checks).
**Тесты**: pytest 898 collected EXIT=0 (Windows); node 67 (23+32+12);
+E2E локально: fr_completion ok=true, reliability ok=true (port 8105).

**Что вошло** (9 пунктов владельца):
1. Компактная нижняя навигация: 4 вкладки + «Ещё» (Монитор/Правила/Топики/
   Резерв/Аккаунты/Доступ в popup-шите; ids/data-tab сохранены).
2. Гиперссылки: BUGFIX `t.me/c/` (внутренний id без префикса `100` — старый
   формат не открывался); `src_link`/`dest_link` в /api/posts и /api/queue;
   ↗ на карточках/очереди/intake; профиль приватного канала НЕ выдумывается.
3. Посты: poster-first видео (кадр + ▶; байты только после тапа — фикс и
   «грузит сразу», и зависаний Mini App); фильтр «только опубликованные»
   (вкл. по умолчанию, единый источник истины — succeeded-запись очереди);
   бейдж «опубликовано» + «Опубликовано ↗» в предпросмотре.
4. Генерация кадра ffmpeg при отправке: видео уходит альбомом [кадр, видео]
   (best-effort; при любом сбое — обычная отправка; кадр сохраняется на
   каноническом посте → реальные превью карточек).
5. Меню «⋯»: повторный тап закрывает.
6. Очередь: серверный фильтр статусов (в работе/только ошибки/завершённые,
   comma-list `status IN`), «Показать раньше» (+50), ссылки на строках.
7. Топики: поясняющая строка, понятные названия источников, форма сгруппирована
   в fieldsets; ФИКС bey-формы (CSS ссылался на несуществующие `--field/
   --card/--line` → белый-on-white в тёмной теме).
8. Зависания Mini App: глобальные window.onerror/unhandledrejection →
   журнал tgvDiag (сбой JS больше не убивает приложение молча).
9. E2E адаптированы: тап ▶ перед стримингом, «Ещё» для второстепенных
   вкладок, снятие фильтра «опубликованные» для внедрённых QA-постов.

**Деплой (выполнен, approvals владельца были ранее)**: backup
`backups/data_pre3153_20261224.db` (integrity ok) → pull `f146119` →
restart → healthz `{"status":"ok","telegram_connected":true}` → новый PID
3564625 без ошибок в журнале → Worker 200. Единственный Traceback в журнале
— известный benign CancelledError старого PID при плановом shutdown.

## 3.15.4 — партия owner-дефектов: ссылки, кадры, форматы, маршрут (24.12.2026)

Отчёт владельца (5 пунктов) → все закрыты:

1. **Приватные каналы/группы всё ещё не кликабельны.** ДВЕ причины:
   (a) `links.py` — порог `chat_id < -1e15` распознавал только 16+ значные
   id, реальные каналы (-100 + 9..13 цифр, напр. -1002123508241) падали в
   fallback «нет публичного хендла» → распознавание по форме («100»-префикс,
   ≥12 цифр); (b) UI — `<a target="_blank">` не работает в WebView Mini
   App → все якоря t.me несут `data-ext`, делегированный обработчик
   (capture-phase, `ui-logic.js`) открывает через `Telegram.WebApp.openLink`
   (fallback `window.open`, никогда не роняет приложение).
2. **Кадр к видео не генерировался.** Telethon `Message.file` оборачивает
   ТОЛЬКО photo/document — для видео это None → file_id не извлекался.
   Извлечение из типизированных атрибутов (video/animation/document/…);
   `media_cache` теперь умеет скачивать по origin_chat+origin_msg_id без
   file_id (единственный надёжный путь Telethon) и громко падает на
   «message has no media» вместо тихого no-op. Подтверждение прода:
   `frame-1209.jpg`, `frame-1210.jpg` (frame_source=auto) созданы сразу
   после деплоя — до этого ноль кадров за сутки.
3. **Противоречие «опубликовано vs не подходит под фильтр».** Опубликованный
   пост теперь ВОЗВРАЩАЕТ факт доставки («✓ Уже опубликовано…»,
   `route-delivered`), гипотетический план сворачивается в `<details>`
   — противоречие на экране больше невозможно по построению.
4. **Форматирование Telegram.** Новый `app/core/rich_text.to_html`
   (экранирование ПЕРЕД конвертацией: **bold**, *italic*, __underline__,
   ~~strike~~, `code`, [label](url), автоссылки; XSS-безопасно,
   javascript: не станет ссылкой). Подписи уходят с `parse_mode=HTML`; UI-превью и
   редактор описаний рендерят серверный HTML (превью == отправка).
5. **Навигация из поста.** Превью: «Исходник ↗» (исходное сообщение) и
   «Опубликовано ↗» (доставленное, только при подтверждённом
   delivered_msg_id). Кэш статики ?v=3.15.4 (WebView Telegram кэширует).

**Бонус-фикс (найден при деплое, hotfix 1505dfe)**: гонка старта — воркер
брал задачи до подключения клиента и permanent dead-letter-ил их с неверной
причиной «message not found» (прода: 1343/1344, восстановлены ре-enqueue,
обрабатываются). Неподготовленный клиент теперь = временная ошибка
(retry с backoff), регрессионный тест включён.

**Проверки**: pytest 911 EXIT=0 (Win), node 70 (24+32+14), ruff clean,
CI GREEN 51525360625 (9d3a20d) + 51528902396 (1505dfe), 3/3 jobs, оба
E2E ok:true (B1–D8 route/fr06 адаптированы под свёрнутый details).

**Деплой**: backup `backups/data_pre3154_20261224.db` (integrity ok) →
pull `1505dfe` → restart → healthz `{"status":"ok","telegram_connected":
true}` → PID 3866566, журнал чистый → Worker/Funnel healthz ok.

## 3.15.5 — вторая партия дефектов владельца (24.12.2026)

Продакшн-тест 3.15.4 выявил 5 дефектов; все закрыты.

1. **Правка поста не доходила до опубликованного сообщения.** Корень:
   topic-путь отправки дискардил результат `send_file` — queue-строка
   завершалась с `delivered_msg_id=NULL` (прода: пост #5009 / task 1363,
   доставка была, ссылки нет). Добавлена аддитивная колонка
   `queue.delivered_msg_ids` (JSON-список: альбом = несколько сообщений),
   `publication_for` фолбэчит на `ids[0]`, `PUT /api/posts/{id}/caption`
   теперь Propagates правку в Telegram через `edit_message` (тот же
   safe-HTML конвертер; честный отчёт `published_updated`/`publish_note`,
   сбой никогда не выдаётся за успех).
2. **Приватные ссылки всё ещё не кликались** (после 3.15.4). Второй корень:
   `rich_text.to_html` генерировал якоря БЕЗ `data-ext` — все гиперссылки
   внутри подписей невидимы для WebView-обработчика (`target=_blank` в Mini
   App no-op). Все якоря (markdown/http/bare t.me) несут `data-ext="1"`;
   селектор обработчика дополнительно ловит плоские t.me-якоря.
3. **Пост #5009 без «Опубликовано ↗»**: корень — п.1. Сам пост #5009
   доставлен ДО фикса, его id сообщения в БД не записан — ссылка
   задним числом недоступна (честно); повторение исключено колонкой
   `delivered_msg_ids` + захватом результата в topic-пути.
4. **«Новый кадр» — ошибка.** Синхронный эндпоинт висел минуты (скачивание
   через MTProxy) — клиент показывал timeout-ошибку, сервер продолжал.
   Теперь POST возвращает `{started:true}` мгновенно, работа в фоне,
   `GET /frame-status` (generating/done/error), UI поллит; если пост
   опубликован — доставленный альбом РЕПУБЛИКУЕТСЯ с новым кадром
   (send → delete old → repoint), честный итог в `publish_note`.
5. **Форматирование в правилах/топиках.** `POST /api/rules/preview` и
   `POST /api/topics/{id}/preview` возвращают safe-HTML доставочной
   подписи; UI-превью рендерят его; обе формы получили подсказку
   «Форматирование Telegram поддерживается». Бонус rich_text: вложенное
   выделение внутри ссылок («[**щавель**](…)» = жирный лейбл) и автоссылки
   для bare «t.me/…»/«telegram.me/…» без схемы; исправлен self-corruption:
   split-защита href не знала про data-ext и портила URL внутри href.

**Проверки**: см. commit-логи; pytest полный, node 76, ruff clean,
CI GREEN (3 jobs, оба E2E ok:true).

**Деплой**: backup `backups/data_pre3155_*.db` → pull → restart →
healthz + journal по новому PID + Worker.

## 3.15.6 — третья партия дефектов владельца (24.12.2026)

Партия из 4 пунктов после реального продакшн-тестирования 3.15.5.

1. **«Только опубликованные» показывал ОТФИЛЬТРОВАННЫЕ посты** (пример
    #14995). Корень: путь «пост отброшен правилами» вызывал
    `queue.complete()` → статус `succeeded` + бейдж «Опубликовано»
    через `publication_for`. Теперь у очереди есть честный терминальный
    статус **`filtered`** (`Queue.filtered()`): не считается
    опубликованным, учитывается в `counts()`, чистится `prune()`,
    безопасен для удаления (`DELETE_SAFE`), в UI — бейдж
    «Отфильтровано» (muted), вне счётчика «успешные» и вне «повторить».
    Исторические строки `succeeded` c событием `video.filtered`
    мигрируются разовым скриптом на проде (только при пустых
    delivered-id — повторные доставки не трогаются).
2. **«Новый кадр» = тот же кадр.** (а) Повторный случайный выбор
    гарантированно отличается от предыдущего момента (не ближе 2%
    длины, до 5 перепривязок); (б) владелец может зафиксировать ТОЧНЫЙ
    момент: поле «сек (пусто=рандом)» рядом с кнопкой + тело
    `POST /regenerate-frame {at_seconds}` (клампится внутрь клипа).
    Путь из меню карточки переведён на тот же async-контракт с
    поллингом (раньше показывал ложный мгновенный успех).
3. **Приватные ссылки не кликабельны (3-й раз). Третий корень — на
    СТОРОНЕ TELEGRAM, а не WebView**: ручная пересылка
    (`/api/forward-post`) слала подпись `parse_mode=None` без
    entities, когда passthrough исходных сущностей невозможен
    (отредактированная/explicit/шаблонная подпись или источник
    недостижим) → ссылка в доставленном сообщении приходила ПРОСТЫМ
    ТЕКСТОМ. Теперь fallback — тот же safe-HTML (`to_html`), что и во
    всех остальных путях («превью == отправка»): ссылка — настоящий
    гиперпереход, инъекции невозможны (escape-first). Доказательство
    механики: read-only аудит доставленного сообщения 1290 (копия
    сессии) показал исходный markdown с TextUrl поверх литералов —
    т.е. подпись была плоским текстом из forward-пути.
4. **«Многое долго грузится».** Замер на проде: SQL мгновенный
    (список постов ~1 мс, healthz ~1 мс), сервер не при чём. Корень —
    кэш-политика статики: `/static/*` отдавались с `no-cache`, т.е.
    КАЖДЫЙ ресурс (8 файлов) при каждом открытии делал полный
    round-trip Telegram WebView → Cloudflare → Funnel → origin
    (~1.4 с на каждый). Все URL ассетов несут `?v=<релиз>` (часть
    ключа кэша и браузера, и CF-edge) → теперь
    `Cache-Control: public, max-age=604800, immutable`; index.html
    остаётся `no-store` (он и есть диспетчер версий). Новый тест
    `test_3156_cache_guard.py` запрещает ассет без `?v=` и
    рассинхрон версий в index.html. Бандл поднят до `?v=3.15.6`.
    Оставшаяся задержка TTFB Worker→Funnel — сеть/инфра, вне кода
    приложения (зафиксировано как ограничение).

**Проверки**: pytest полный (EXIT=0), node 3 файла зелёные, ruff
clean, CI 3 jobs, E2E ok:true (см. commit-логи).

## 3.15.7 — четвёртая партия дефектов владельца (26.12.2026)

Коммиты: `eb872aa` (основное), `a556457` (фикс гонки рефайна, найденной
CI Browser E2E). CI run **51859620844** — 3/3 jobs зелёные.

1. **Приватные ссылки не кликабельны (4-й рефайл).** Цепочка ссылок в
   Mini App перепроверена end-to-end в реальном браузере (локальный стенд
   `qa-artifacts/browser_links_stand.py` = реальный `build_app` +
   реальный `static/` + mock Telegram SDK): карточка поста → превью →
   в подписи 3 якоря с `data-ext` (`https://t.me/+lTnxTiYDH1plODk6`,
   `https://t.me/c/4202424528/1281`, `https://t.me/sborpor_links`),
   клик по «щавель» → SDK-вызов `openLink:https://t.me/+lTnxTiYDH1plODk6`.
   Фиксы 3.15.4/3.15.6 (бэкенд-ссылки, safe-HTML при отправке/пересылке)
   в силе; свидетельства — `qa-artifacts/3157_browser_evidence.md`.
2. **«Многое всё ещё грузится долго».** Замер прода: SQL списка 100
   постов ~1.3 мс, count ~1 мс, обход publication_for ~0.4 мс — сервер не
   узкое место; платим за число round-trip'ов Worker→Funnel (~0.6–1.4 с
   TTFB каждый). Сделано:
   - превью открывается МГНОВЕННО из кэшированной строки списка (без
     сети), затем ОДИН уточняющий запрос;
   - `GET /api/posts/{id}?include=route,forwarded` отдаёт одной
     посылкой детали + план маршрута + историю ручных отправок + состояние
     генерации кадра (`frame_state`); раньше превью делало 4 запроса
     (детали, route-preview, forwarded, frame-status) → теперь 1 (+медиа).
     Отдельные эндпоинты сохранены (обратная совместимость);
   - уточняющий ответ НЕ перерисовывает лист целиком, а патчит текстовые
     блоки (подпись, ссылки, заголовок, маршрут, история, состояние кадра) —
     живой `<video>` с тикетом не уничтожается (гонку поймал CI E2E);
   - миниатюры списка грузятся лениво (IntersectionObserver по видимому
     `.mwrap`, запас 250px, fallback без IO) вместо 100 параллельных
     `/thumb`-запросов;
   - мгновенная отрисовка полная: список отдаёт `source` (заголовок,
     «К источнику») и `item_links` альбома.
3. **«Новый кадр» — постоянно ошибка».**
   - ручная регенерация теперь логирует старт/успех/ошибку и длительность
     (раньше не логировала НИЧЕГО — сбой был недиагностируем);
   - UI ждёт до ~10 минут, показывает «Скачивание видео…», при 409
     «уже генерируется» ПРОДОЛЖАЕТ опрос, а не показывает ошибку; при
     пропавшей задаче (рестарт сервиса) — честное сообщение вместо
     прежнего ложного «Кадр уже обновлён»;
   - один retry при транзиентном сбое скачивания (SourceGone — постоянный: источник удалён).
4. **Тосты поверх открытого превью.** `.toast` `z-index: 99 → 400`
   (выше `.tmodal` 200): проверено в браузере — красный тост виден поверх
   модалки превью (скриншот в свидетельствах).
5. **Правка подписи/новый кадр → опубликованная копия.**
   - корень «не обновляется»: re-publish кадра звал
     `get_messages(ids=<int>)` и индексировал одиночное `Message` как
     `msgs[0]` → TypeError проглатывался → на КАЖДОЙ перепубликации
     «исходное видео недоступно»; теперь `ids=[id]` и терпимость к обеим
     формам;
   - и правка подписи (`PUT /caption`), и перепубликация используют
     РЕНДЕРЕННУЮ подпись (`_delivered_caption_text` = тот же рендерер, что
     превью/отправка) — шаблон/mode больше не теряется, а правка,
     сделанная во время генерации кадра, попадает в переопубликованное
     сообщение.

**Проверки**: локально полный pytest на `eb872aa` — EXIT=0
(`qa-artifacts/3157_pytest_full2.txt`); после фикса гонки — CI run
51859620844: Python 3.12 backend (полный pytest) + Frontend logic (node
25+34+18=77) + Browser E2E (FR ok:true, 3.14.1 reliability ok:true) — все
зелёные; локальные прогоны обоих E2E — ok:true; ruff clean; браузерный
стенд — без ошибок консоли.

**Деплой**: backup `backups/data_pre3157_20261226.db` (integrity ok,
4.0 МБ, posts 1368, queue 1425) → `git pull --ff-only` → `a556457` →
`systemctl restart tg-video.service` → PID 1110042, `/healthz`
`{"status":"ok","telegram_connected":true}`, journal без warning/error,
index отдаёт `?v=3.15.7`, `/static/*` immutable, Worker healthz ok.

### 3.15.7 hotfix `805a961` — подпись альбома: целиться в ПЕРВОго участника

Прода-аудит (read-only, копия сессии, 26.12): доставка — это **альбом**
(кадр-фото + видео, общий `grouped_id`); Telegram хранит и показывает
подпись альбома у **первого** участника (подтверждено: msg 1401 photo —
`caption_len=156` с 3 кликабельными `MessageEntityTextUrl`; msg 1402
video — `caption_len=0`). `queue.delivered_msg_id` — ПОСЛЕДНИЙ
отправленный id (видео), поэтому `PUT /caption` правил невидимый
участник: «правка не меняет опубликованную копию» выжила даже после
рендера-фикса 3.15.7. Пропагация теперь целится в
`delivered_msg_ids[0]` (фолбэк — `delivered_msg_id` для одиночных
доставок). Тест `test_caption_propagation_targets_first_album_member`
(red → green); CI run 51947347845 — 3/3 jobs зелёные; деплой:
backup `data_pre3157b_20261226.db` (integrity ok, posts 1412, queue
1460) → PID 1600191, healthz ok, `telegram_connected: true`, journal
чистый, Worker ok.

## 3.15.8 — устойчивость перегенерации кадра (26.12.2026, `a03294c`)

Владелец третий раз зафиксировал ошибки «Новый кадр». Прод-доказательства
(журнал): 5 ручных перегенераций (посты 1416/1408/1382/1355/1398, видео
76–271 МБ) все НАЧАЛИСЬ (скачивания видны), ни одна не завершилась —
пять параллельных полных скачиваний голодали один канал MTProxy; UI
сообщал об ошибке, потому что ОДИН транзиентный сбой статус-опроса
(25-секундный таймаут `api()` в «коричневом окне» Worker B ~16:40–17:20
МСК) прерывал ожидание.

Правки (CI 51966151593 — 3/3 jobs зелёные):

- оба цикла `pollLeft` в `static/ui-posts.js` ретраят транзиентные сбои
  статус-опроса до 5 раз (бюджет сбрасывается на успехе);
- сервер ограничивает одновременные ручные перегенерации семафором
  `asyncio.Semaphore(2)` (шов `_regen_body_for_test` для тестов);
- drop-in `MEDIA_CACHE_MAX_MB` 1024 → 8192 (кэш был упёрт в лимит и
  вытеснял файлы по 356 МБ; свободно на диске 814 ГБ);
- `?v=3.15.8`; тесты `tests/test_3158_frame_resilience.py` (2) + node
  guard (19 в ui-posts). Деплой: backup `data_pre3158_20261226.db`
  (posts 1419, queue 1465) → PID 1698498, healthz ok, Worker ok.

## 3.15.9 — кликабельные источники + кэш, который владелец чистит сам (26.12.2026, `ffcc317` + `8cd806e`)

Партия дефектов владельца (4-я формулировка):

1. **«Источники»: приватные каналы не кликабельны** (`ffcc317`).
   Причина: `renderSources()` выдавал `data-open` только при наличии
   `username`; у приватных каналов/групп его нет — клик был мёртвым.
   Правки:
   - `links.channel_link()` строит member-only форму `https://t.me/c/<internal>`
     для приватных каналов/групп с реальными `-100…` id (та же форма, что
     даёт сам Telegram «copy link»); публичный `@username` по-прежнему в
     приоритете; legacy-базы (короткие id) честно остаются без ссылки;
   - `GET /api/state` — каждая строка источника несёт `open_link`;
   - название источника кликабельно ВСЕГДА (`data-openurl`); t.me-ссылки
     открываются через `WebApp.openTelegramLink` (членская `t.me/c/`-ссылка
     не открывается во внешнем браузере — только в клиенте, где чат есть);
   - текст бейджа «прямой ссылки не даёт» удалён (больше не правда).
   Проверка в РЕАЛЬНОМ браузере (стенд `qa-artifacts/browser_sources_stand.py`,
   playwright): клик по приватному «Щавель приватный» →
   `openTelegramLink:https://t.me/c/2123508241`; публичный →
   `openTelegramLink:https://t.me/technoreview`. Тесты: 4 (формы ссылок +
   `open_link` в state) + node guard.
2. **«Кадры убирать в кэш, который я смогу очистить»** (`8cd806e`).
   - `storage.purge_caches` — полная очистка каталога кадров и/или
     media-кэша (оба — чистые кэши: кадры пересоздаются из видео, медиа
     докачиваются заново; БД/сессия/пользовательские данные не трогаются);
   - `POST /api/storage/purge` — owner-only, аудит, dry-run, 400 без цели;
   - панель «Мониторинг → Бэкапы → Хранилище»: кнопки «Очистить кадры»
     и «Очистить media-кэш» с подтверждением и тостом объёма;
   - тесты: unit + API (403 не-owner, dry-run, аудит) + 2 node guard.

Про «мгновенность» кадров — честно: MTProto не поддерживает выборочное
скачивание байтового диапазона, поэтому НОВОЕ видео физически требует
полного скачивания через MTProxy (минуты для сотен МБ). Повторная
генерация уже мгновенна, пока файл в media-кэше (8 ГиБ с 3.15.8);
кнопки очистки дают владельцу контроль над occupation этого кэша.
