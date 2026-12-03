# 3.5.2 — Журнал итераций

Каждая итерация: изменение → тесты (pytest + E2E) → артефакты → статус.
Циклы A–E: A = pytest, B = E2E-сессии, C = визуальная проверка (noVNC/шоты),
D = регрессия всего suites, E = production-проверка после деплоя.

## Итерация 1 — инвентаризация, baseline, D6/D7
- Инвентаризация tg-video (mymp4) и mysw_bot, production-статус:
  tg-video.service ok, healthz ok, worker ok, bot TG-VIDEO ok.
- Baseline в Docker QA (Docker + Chromium + noVNC):
  user_session 22 checks ok; ux_qa 49/49; visual_qa 219/219 (89 shots);
  edge_session 16/16; pytest 123/123.
- D6 (дубликаты категорий): подтверждён в QA-API, исправлен —
  server-side 409 на create/rename (нормализация trim+casefold),
  UI precheck, pytest 3 новых, E2E-блок в edge_session (21/21).
  Production-БД: дубликатов нет, миграция данных не нужна.
- D7 (правила применяются?): подтверждено, что RuleResolver.effective
  вызывается в конвейере (processor.process/_caption) — не дефект.
- Артефакты: baseline-{user,ux,visual,edge}, d6-e2e, reports.

## Итерация 2 — C1 (quick-add) и C2 (пауза/резюм источника)
### Изменения
- `index.html`:
  - `#btnAddSrc` в шапке «Источники» + модал `addsrc-form` (поле ref,
    inline-валидация пустого значения);
  - честные toast: «добавлен в список» / «уже в списке» /
    «найден, но нет в диалогах учётки — в список не попадёт» /
    «cannot resolve: …»;
  - на карточке источника ⏸ `data-pause` / ▶ `data-resume`,
    бейдж `.badge.pause` («⏸ до HH:MM» / «⏸ ∞»), состояние из
    `GET /api/pauses` (`S.paused`, `loadPauses()`);
  - `openPauseModal(id)` — модал `pause-form` (1ч/6ч/12ч/24ч/бессрочно),
    `resumeSource(id)`.
- `tests/e2e/c1c2_session.py` — новая E2E-сессия: C1 11 шагов, C2 10 шагов.
- `tests/e2e/fixture_app.py` — fixture повторил production-семантику:
  `iter_dialogs()` + перечисление диалогов в refresher (как
  `refresh_sources` в app.py), `db_lock=threading.RLock()`
  (already_assigned/аудит работают), новые сущности:
  `newqa_channel` (resolvable, не в диалогах), `qa_newin_dialogs`
  (в диалогах, нет в БД — попадает в список после refresh).
- `tests/test_ops.py::test_add_source_endpoint` — pytest для add-source.

### Проверки
- pytest: 129/129 passed.
- E2E c1c2: C1 11/11, C2 10/10; console errors 0; bad responses 0.
  Артефакты: c1c2/ (6 шотов + session.json).
- Регрессия: user_session 25/25; ux_qa 49/49; visual_qa 219/219 (89 shots);
  edge_session 21/21; console errors 0; bad responses 0.

### Статус
C1 — закрыто. C2 — закрыто. Следующая: C3/C4 (бэкап UI), затем C5/C6,
потом B-класс (mysw_bot: B5 queue pause через API, B8, B4), UX-полировка,
деплой и final-report.

## Итерация 3 — C3–C6 (бэкап/данные/настройки/аудит) + D8
### Изменения
- `app/core/backup.py`: `backup_info` возвращает полный список копий
  `backups` (для выбора конкретной копии в UI).
- `static/ui-ops.js` (панель «Резерв»):
  - C3: карточки копий (название, размер, время, «последняя») +
    «Восстановить» → подтверждение → `POST /api/backup/restore` →
    панель плана (safety-копия, шаги оператора, откат) или честная
    ошибка integrity; план закрывается.
  - C4: «Данные» — JSON/CSV-скачивание, импорт JSON (файл → подтверждение
    → POST /api/import → сводка added/updated/conflicts/errors).
  - C5: «Очередь → Настройки» — форма (3 поля) → PUT /api/settings.
  - C6: «Последние операции» — read-only топ-20 из GET /api/audit.
- `tests/e2e/c3c4_session.py` — новая E2E-сессия, 20 шагов.
- `tests/e2e/fixture_app.py` (D8): изоляция backup-модуля в workdir
  (BACKUP_DIR/DATA_DIR/BACKUP_SCRIPT), валидная + повреждённая копия.
- `tests/test_backup.py` (D8): autouse-изоляция pytest-тестов,
  новый тест списка бэкапов.

### Проверки
- pytest: 130/130 passed.
- E2E c3c4: 20/20; console errors 0; bad responses 0.
- Полная регрессия: user_session 25/25; ux_qa 49/49; visual_qa 219/219
  (89 shots); edge_session 21/21; c1c2 11/11+10/10; 0 ошибок везде.

### Статус
C3, C4, C5, C6 — закрыты. D8 — исправлен. Осталось: B-класс (mysw_bot:
B5, B8, B4), UX-полировка 320–768px, деплой mymp4+mysw_bot, final-report.

## Итерация 4 — B5 (бот: пауза очереди) + аудит API-кнопок + деплой
### Изменения
- `mysw_bot/bot.py` (B5): `tgv_queue_set_paused(paused) -> bool`:
  TGV_DB-константа, sqlite timeout=15, upsert `settings.queue_paused` +
  INSERT `admin_audit` (queue.pause/queue.resume, detail 'mysw_bot') в
  одной транзакции, readback-проверка; колбэки показывают честный
  результат (успех/ошибка). Auth-модель tg-video не менялась: бот не
  может вызвать HTTP API (только initData владельца).
- `tg-video app/api/ops.py`: `POST /api/queue/pause|resume` пишут
  `admin_audit` (queue.pause/queue.resume) + event queue.paused/resumed
  — Mini App и бот оставляют одинаковый след.
- `tg-video tests/test_ops.py`: assert audit-записей после pause/resume.

### Проверки
- SQL-путь B5: scratch-БД production-схемы — pause/resume + аудит +
  readback (B5_OK).
- mysw_bot pytest (test.sh, production-образ): 78 passed.
- tg-video pytest: 130 passed.

### Публикация и деплой
- mysw_bot: commit 4a1ff72 → origin/main (подтверждено ls-remote).
- mymp4: commits 14b9f06, 5b1382f, 5d032fc → origin/main.
- mybot: DEPLOYMENT SUCCESS 4a1ff725c822 (container running, 0 restarts,
  HOST_SSH OK, TELEGRAM_API OK; rollback-контейнер сохранён).
- tg-video.service: перезапуск, new PID, healthz ok, telegram_connected
  true, queue worker started; код 5d032fc подтверждён.
- Публичный worker: /healthz ok, / и /static/ui-ops.js → 200.
