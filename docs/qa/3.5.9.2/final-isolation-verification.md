# 3.5.9.2 — Финальная проверка изоляции тестов (backup / restore)

## A. Статус
**FIXED** — обнаружен и закрыт один реальный пробел (`create_backup()` не
перекрывался guard'ом и при наличии внешнего скрипта мог бы запустить
`subprocess.run` из теста). Исправление внесено в тестовую инфраструктуру
(конфигурация + регресс-тесты), runtime-код приложения **не изменён**.

## B. Backup isolation

### `create_backup()` (внешний скрипт)
- Путь: `BACKUP_SCRIPT = Path.home()/bin/backup_tg_video_db.py`; запуск —
  `subprocess.run([sys.executable, str(BACKUP_SCRIPT)], capture_output, text,
  timeout=300)`. **Аргументы не передают DB/backup path** — скрипт определяет
  пути сам; поэтому его **нельзя** безопасно перенаправить аргументами.
- **Реальный скрипт НЕ запускался** ни в одном тесте (доказано):
  - до изменений guard'а `BACKUP_SCRIPT` не покрывался перенаправлением →
    оставался латентный канал: тест, вызывающий `create_backup()` при наличии
    скрипта, запустил бы реальный `subprocess.run`.
  - **Исправление** (conftest autouse): `backup.BACKUP_SCRIPT` →
    `tmp_path/backup_tg_video_db.py` (**не существует**) → `is_file()`=False →
    безопасная ошибка `script not found` **до** `subprocess.run`.
  - **Доказательство** (`tests/test_isolation.py::test_create_backup_never_runs_real_script`):
    `subprocess.run` «забомблен» (любой вызов → AssertionError); `create_backup()`
    возвращает `{"ok": False, "error": "script not found: <tmp>..."}`, а
    `subprocess.run` **не вызван** (`called == []`). Путь в ошибке — временный,
    не реальный `~/bin/...`.

### `restore_plan()` (safety snapshot)
- `_live_db_path(database)` берёт путь через `PRAGMA database_list` → для
  fixture это `tmp_path/test.db` (временный). Fallback
  (`.../data/data.db`) **не срабатывает**, т.к. `PRAGMA` всегда возвращает путь.
- Safety snapshot пишется в **модульную глобальную** `DATA_DIR` (backup.py:120),
  которую conftest **перенаправляет** в `tmp_path`.
- **Доказательство** (`test_restore_plan_safety_snapshot_stays_in_tmp`):
  `plan["safety_backup"]` — файл **в `tmp_path`**, реально существует, и **нет**
  файла с тем же именем в реальном `data/` каталоге проекта.
- `test_restore_plan_missing_backup_fails_safely`: отсутствующий backup →
  `{"ok": False, "error": "backup not found"}`, safety snapshot **не создаётся**
  (нет fallback на production path).
- Внешние backup/restore-процедуры (subprocess) в этих тестах **не запускались**.

### Пути, куда тесты реально записывали
- `tmp_path/test.db`, `tmp_path/schema.db` (fixture БД);
- `tmp_path/prod-data/restore-safety-*.db` (safety snapshot);
- `tmp_path/prod-backups/` (перенаправленный BACKUP_DIR).
- **Ничего** в реальном `data/` (подтверждено diff'ом каталога до/после).

## C. DB isolation
- **Точки открытия SQLite в тестах**: только `tests/conftest.py`
  (`tmp_path/test.db`, `tmp_path/schema.db`) и `app/core/backup.py`
  (`_integrity` → `mode=ro`; `restore_plan` safety → tmp DATA_DIR). `app.py`
  открывает `config.DATA_DIR/data.db` при импорте, но **не импортируется ни
  одним тестом**.
- **Механизм DB path**: `Database.__init__(conn)` принимает **явное**
  соединение; дефолтного пути/авто-подключения нет. `config.DATA_DIR`
  определяется один раз (`ROOT_DIR/data`) и импортируется **только**
  `app/core/backup.py`.
- **Отсутствие production fallback**: подтверждено — ни один test-модуль не
  ссылается на `data.db`/`DB_PATH`/env/`config.DATA_DIR`; fixture передаёт
  временную БД; при отсутствии backup файла операция завершается ошибкой, а не
  переключением на production.
- **Защита `DATA_DIR` и `BACKUP_DIR`**: conftest autouse перенаправляет
  `config.DATA_DIR`, `backup.DATA_DIR`, `backup.BACKUP_DIR`,
  **и `backup.BACKUP_SCRIPT`** (новое в 3.5.9.2) в `tmp_path` на весь прогон.
- **Результаты по временным каталогам**: реальный `data/` **без изменений**
  после всех прогонов (0 test.db / restore-safety / x.db / schema.db).

## D. QA (все на Windows, проектный venv)
- `pytest tests/` — **148 passed** (было 143; **+5** новых
  `tests/test_isolation.py`).
- `pytest tests/test_backup.py` (отдельно, первый в очереди) — **4 passed**
  (order-independence: guard активен независимо от порядка).
- `pytest tests/test_isolation.py` — **5 passed**; ключевые тесты проходят и
  по одиночке.
- Node.js `tests/frontend/` — **19 passed** (frontend не менялся, базовая
  проверка).
- E2E — **не запускался** (нет изменений UI, по §10 не требуется).
- Реальный `data/` после прогонов — **без новых файлов** (diff до/после пуст).

## E. Git
- Исходный HEAD: **`547b953`** (== origin/main, clean).
- Изменённые файлы: `tests/conftest.py` (+ перенаправление `BACKUP_SCRIPT`),
  `tests/test_isolation.py` (новый). **Runtime-код `app/` не менялся.**
- Commit: см. ниже (один логичный commit). origin/main обновлён после push.
- Незакоммиченных пользовательских изменений до начала не было.

## F. Production
**Production не использовался и не изменялся в этой задаче.** Не выполнялись:
SSH, подключение к GMKtec, production DB queries, backup, pytest на сервере,
deployment, restart. GMKtec DevOps MCP не использовался. Все проверки — только
локальная рабочая копия на Windows с временными каталогами и подменёнными
внешними вызовами; реальный backup script **не запускался**.

## K. Критерий завершения — подтверждено
1. pytest работает только с временными БД — **да** (fixture + guard).
2. `create_backup()` не может незаметно запустить реальный скрипт из теста —
   **да** (BACKUP_SCRIPT → несуществующий tmp path; доказано тестом с бомбой
   на `subprocess.run`).
3. `restore_plan()` не записывает safety snapshot в рабочий `data/` — **да**
   (tmp DATA_DIR; доказано тестом).
4. Production DB path не используется тестами — **да** (никакой test-модуль его
   не référencит; app.py не импортируется).
5. Внешние backup/restore-вызовы безопасно изолированы — **да**.
6. Полный pytest проходит на Windows — **да** (148).
7. После тестирования нет новых файлов в рабочем `data/` — **да**.
8. Документация и Git отражают фактическое состояние — **да**.
