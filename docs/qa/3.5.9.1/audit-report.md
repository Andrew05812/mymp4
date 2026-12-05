# 3.5.9.1 — Аудит изоляции тестов от production

## 1. Цель
Установить фактические последствия запуска `pytest`/`ruff`/`compileall` на
production GMKtec K12 при релизе 3.5.9, выяснить, какую БД использовали тесты,
могли ли они записать данные в production SQLite, и исправить ошибочную
инструкцию в deployment runbook.

## 2. Фактическое место выполнения pytest
- **pytest действительно запускался на GMKtec.** В релизе 3.5.9 команда
  `.venv/bin/python -m pytest tests/ -q` выполнялась через MCP-инструмент
  `shell_exec` (удалённый bash на `mysw`), в каталоге
  `/home/adelf/projects/tg-video`, пользователем `adelf`, на commit `6a3ffb4`.
  Формулировка «production pytest» в отчёте **не ошибочна** — команда была
  удалённой.
- **Но** `pytest tests/` собирает **только 18 модулей `test_*.py`** (143
  теста) в `tests/`; `tests/e2e/*.py` **не собираются** (это standalone-скрипты,
  не `test_*`). Проверено `pytest --collect-only`: 143 collected, 0 из `e2e/`.

## 3. Какую БД использовали тесты (и могли ли затронуть production)
**Тесты используют только изолированные временные БД — production НЕ затронут.**
Подтверждено кодом:
- `tests/conftest.py` fixture `db`/`raw_conn` открывают `tmp_path/test.db` /
  `tmp_path/schema.db` и передают **уже открытое соединение** в
  `Database.__init__(conn)` — путь к `data/data.db` нигде не упоминается.
- `app/core/db.py` **не** имеет дефолтного пути к БД, **не** читает `.env`
  и **не** подключается автоматически при импорте (`Database` требует явный
  `conn`). Импорт app-модулей **не** открывает production БД.
- Ни один из 18 test-модулей **не** ссылается на `data.db`, `DB_PATH`,
  `DATABASE_URL`, `os.environ` или production-путь.
- `app/api.build_app(database=db, ...)` получает БД **явно** (тесты передают
  fixture `db`; `test_cache_headers` даже `database=None`).
- Единственный код-ссылка на реальный диск-путь данных — `config.DATA_DIR`
  (`ROOT_DIR/data`) и `app/core/backup.BACKUP_DIR`. Это единственный потенциальный
  канал записи в production (см. §9).

### Таблица изоляции
| Группа тестов | Используемая БД | Место | Запись в production? |
|---|---|---|---|
| Processor / Queue / Events / Rules / Forward / Sources / Auth / Avatars / Pause / Notify / Monitoring / Categories / Import-Export | fixture `db` → `tmp_path/test.db` | `/tmp/pytest-of-adelf/pytest-XXX/test_*…/test.db` | **Нет** |
| DB (schema/migration) | fixture `db` + `raw_conn` → `tmp_path/*.db` | `tmp_path` | **Нет** |
| Backup | fixture `db` + `_isolate_backup_paths` (→ `tmp_path`), теперь и autouse-guard | `tmp_path` | **Нет** |
| API / cache-headers | `build_app(database=db)` / `database=None` | `tmp_path` | **Нет** |

## 4. Проверка production DB (read-only, GMKtec)
- `data/data.db`: `integrity_check` **ok**, schema **v6**, 13 таблиц.
- **Сравнение с backup до deploy** (`backup-3.5.9-pre-deploy-20261205-114434.db`):
  - queue 519 → **523** (succeeded 515→519, dead_letter 4→4, +4 — реальные доставки);
  - events 1640 → **1654** (+14); sent 473 → **476** (+3); **sources 7 → 7 (без изменений)**.
  - Новые события 1641–1654: `queue.recovered`/`system.start` (рестарт при
    deploy) + `video.enqueued/processed/delivered/filtered` для **реальных**
    channel-id (`-1003782664380`, `-1002022757454`, `-1001778342719`). **Нет**
    тестовых source-id, тестовых etype или пробелов в id.
  - Вывод: рост записей — **законная работа приложения** после deploy, а не
    тесты. Отсутствие изменения `sources` (7) — ключевой признак: тестовые
    источники не добавлялись.

## 5. Доказательство, что pytest использовал tmp (а не data/)
- На сервере существует `/tmp/pytest-of-adelf/pytest-201|202|203` (дата
  **Dec 5 11:47–11:48** = ровно запуск 3.5.9) — это базовый каталог `tmp_path`
  pytest. Внутри `pytest-203/` **105 файлов `test.db`** (по одному на тест,
  ~122 KB), например `test_floodwait_emits_single_re0/test.db` — это регресс-тесты
  D-357-2. **Тестовые БД созданы в `/tmp/pytest-of-adelf/…`, а не в `data/data.db`.**
- В каталоге `data/` production **нет** `test.db`/`x.db`/`schema.db`/
  `restore-safety-*` от тестового прогона (только `data.db` + собственные
  `restore-safety-*`/`backup-*` приложения).

## 6. Анализ deployment runbook
- **`docs/DEPLOYMENT.md` «Updating» действительно предписывал** выполнять на
  production `pytest tests/ -q` и `ruff check app/ app.py`. Это и привело к
  запуску pytest на GMKtec в 3.5.9 (бессмысленно с точки зрения политики, хотя
  и безвредно по данным — тесты изолированы).
- Иная документация (`docs/qa/*/…`) — исторические логи фактических релизов, а
  не инструкции; не переписывалась.

## 7. Обнаруженные риски
- **RISK_FOUND_NO_DATA_DAMAGE**: runbook заставлял запускать QA на production.
  Фактической записи тестов в production **не было** (тесты изолированы
  `tmp_path`), но конфигурация была **небезопасной по политике** и создавала
  риск, что будущий тест, обращающийся к `config.DATA_DIR` (см. `backup.py`),
  мог бы записать в `data/` без явного monkeypatch.
- Латентный канал: `config.DATA_DIR` = `ROOT_DIR/data`; `app/core/backup.py`
  использует его для `data.db`/safety-снимков. `test_backup` ранее защищался
  только локальным `_isolate_backup_paths`; новый/другой тест мог бы забыть.

## 8. Выполненные исправления
1. **`docs/DEPLOYMENT.md`** — раздел «Updating» разбит на:
   - **Pre-deploy QA** (Windows/CI): `pytest`, `node --test`, `ruff` — **не на
     production**;
   - **Deployment** (GMKtec): WAL-aware backup → `git pull` → `compileall`
     (только проверка компиляции/импортов) → `restart`;
   - **Post-deploy verification** (GMKtec, read-only): `status`, `healthz`,
     журнал, очередь через `mode=ro` + `query_only=ON`.
   - `pytest`/`ruff` **убраны** из production-процедуры; добавлено предупреждение
     о запрете тестовых записей/мутаций/VACUUM/restore поверх живой БД.
2. **`tests/conftest.py`** — добавлен **autouse** fixture
   `_redirect_production_data_paths`, который на весь прогон перенаправляет
   `config.DATA_DIR` и `app.core.backup.{DATA_DIR,BACKUP_DIR}` в `tmp_path`.
   Это закрывает латентный канал: даже тест, вызывающий `backup.*` без своего
   monkeypatch, не сможет записать в production `data/`. Минимально, в стиле
   существующего idiom проекта, без введения сложной конфигурации.

## 9. Результаты локальных тестов (после исправлений, Windows)
- `pytest tests/` — **143 passed** (guard активен).
- `node --test tests/frontend/` — **19 passed**.
- `tests/e2e/e2e_358_album.py` — **12/12** (fixture scratch, не production).
- Реальный `data/` каталог **не изменялся** прогоном (0 test.db / restore-safety
  от тестов).

## 10. Ограничения расследования
- Полную историю выполнения команд 3.5.9 (shell history на сервере) не
  восстанавливал; факт удалённого pytest подтверждён тем, что команды 3.5.9
  выполнялись через MCP `shell_exec` на `mysw`, и наличием
  `/tmp/pytest-of-adelf/pytest-20*` с датой запуска.
- Не удалял `/tmp/pytest-of-adelf/*` (это артефакты pytest, не production-данные;
  очистка не входит в задачу и не требуется для корректности вывода).
- Не изменял production в рамках этой задачи: **нет** deployment, **нет**
  restart, **нет** DB-mutations — только read-only диагностика.
