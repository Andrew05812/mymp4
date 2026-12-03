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
