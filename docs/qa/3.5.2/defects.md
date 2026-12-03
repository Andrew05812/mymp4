# 3.5.2 — Дефекты и их статус

## D6 — Дубликаты категорий (исправлен, итерация 1)

**Суть.** Категория создавалась повторно с тем же именем (в т.ч. с другой
величиной регистра и пробелами по краям) и тем же или другим topic_id.
В Mini App дубликаты неразличимы: чипы и селекторы показывают только имя.

**Воспроизведение (фикс-БД, до исправления).**
- `POST /api/categories` `{"name":"D6 Probe","topic_id":7777}` → 200
- повтор тот же → 200 (id 6), `"  d6 probe  "` → 200 (id 7), тот же name с
  другим topic → 200 (id 8). Итог: 4 визуально одинаковые категории.
- Production-БД: дубликатов нет (4 категории, имена уникальны) — миграция
  данных не потребовалась.

**Решение (бизнес-логика).** Имя категории — её пользовательская идентичность
(чипы, дропдаун назначения, список в боте). Уникальность по нормализованному
имени (trim + case-insensitive) покрывает и точные дубли, и «дубли с другим
topic», у которых дропдаун был бы неоднозначен.

**Изменения.**
- `app/api/__init__.py`: `_find_category_by_name()`; `POST /api/categories`
  и `PUT /api/categories/{id}` отвечают 409 «Категория с таким именем уже
  существует» (при редактировании — без саммопирательства).
- `index.html`: `validateCategory(v, existingId)` — локальная проверка
  дубликата по `S.categories` с тем же нормализованным именем; серверная 409
  остаётся финальным авторитетом.
- `tests/test_categories.py` (3 теста): дубли при создании (exact,
  case/whitespace), 409, уникальные имена проходят; rename на чужое имя →
  409; rename на своё же имя (другой topic/mins) → 200.
- `tests/e2e/edge_session.py`: шаги 2b (5 проверок UI): создание, отклонение
  case/whitespace-дубля с inline-ошибкой и открытой формой, отклонение
  rename на существующее имя, успешный rename на уникальное, cleanup.

**Проверено.** pytest 128/128 (вкл. 3 новых); E2E edge 21/21 на фикс-БД
(0 console errors, 0 bad responses), артефакты `docs/qa/3.5.2/d6-e2e/`
(05-d6-dup-create.png, 06-d6-rename.png).

**Ограничение (осознанное).** Импорт (`/api/import`) не дедуплицирует имена —
операторская операция; при импорте дубликатов они появятся. Отмечено как
кандидат 3.5.3, не блокирует задачу.

## D7 — Правила сохраняются, применяются ли к видео? (подтверждено: ДА, дефекта нет)

Исследование 3.5.1 ставило вопрос. Проверка конвейера (3.5.2):

- `app/core/rules.py` `RuleResolver.effective(source_id, category_id)` —
  цепочка global → category → source, с fallback `min_seconds` категории.
- `app/core/processor.py`:
  - `process()`: `allowed, reason = self.resolver.evaluate_message(...)` —
    каждое видео фильтруется (тип медиа, min_duration, ключевые слова,
    альбомы); отфильтрованное → событие `VIDEO_FILTERED`, задача complete.
  - `_caption()`: `cfg = self.resolver.effective(...)` — шаблон/режим
    подписи применяются к каждому видео.
- `app.py`: `VideoProcessor(resolver=rule_resolver, ...)` — production-
  конвейер работает именно с этим resolver'ом.
- Тесты: `tests/test_rules.py` (зелёные, pytest 128/128); E2E user_session:
  «rule saved», «rule persists after refresh».

**Вывод:** D7 — не дефект. Правила применяются к обработке и доставке видео
с сохранением. Документируется как подтверждённый сценарий.

## D8 — QA-fixture загрязнял production-пути при операции с бэкапами (исправлен, итерация 3)

`app/core/backup.py` импортирует `DATA_DIR` из `config` (= production
`/home/adelf/projects/tg-video/data`) и `BACKUP_SCRIPT` (= production
`~/bin/backup_tg_video_db.py`). Fixture-приложение использовало тот же
модуль: любой restore-план из QA создавал страховый снимок рядом с
production-БД, а «Создать копию» в QA запускал production-скрипт
бэкапа (он и запускался во всех baseline-прогонах user_session).

**Исправление (tests/e2e/fixture_app.py):** `backup_mod.BACKUP_DIR`,
`backup_mod.DATA_DIR` и `backup_mod.BACKUP_SCRIPT` переопределяются
в рамках throwaway workdir; локальный backup-скрипт повторяет
production-семантику (copy2 + timestamp). В `tests/test_backup.py`
добавлен autouse-fixture c monkeypatch того же — pytest тоже не
трогает production-пути. Новые тесты: `test_backup_info_lists_backups`.
Проверено: pytest 130/130; E2E c3c4 20/20 (create/restore/import).

## B5 — Бот пишет паузу очереди напрямую в production-БД (ИСПРАВЛЕН, итерация 4)

`mysw_bot/bot.py` (TG-VIDEO section): «Пауза 1ч/24ч/∞» выполняет
`INSERT INTO settings(key,value) VALUES('queue_paused',...)` через
`host_run` + sqlite3, минуя FastAPI API `POST /api/queue/pause`.
Mini App и API — единственный согласованный путь (события, аудит,
семантика).
**Объяснение (итерация 3):** API tg-video защищено строго
Telegram WebApp initData владельца (HMAC по bot-токену, owner_id);
mysw_bot не может его сгенерировать. Расширение модели авторизации
(service-токен) — отдельное решение, требующее согласования.
Поэтому исправление B5 = надёжный и аудируемый доступ бота к
общей БД (транзакция, аудит в admin_audit, централизованный путь,
проверка результата), без изменения auth-политики.

**Реализация (mysw_bot, commit 4a1ff72):** `tgv_queue_set_paused(paused) ->
bool` — TGV_DB-константа, connect timeout=15, upsert settings + INSERT
admin_audit (action queue.pause/queue.resume, detail 'mysw_bot') в одной
транзакции, commit, readback-проверка значения; колбэки показывают
честный результат («⏸ Очередь поставлена на паузу» / «❌ Не удалось»).
Параллельно в tg-video (commit 5d032fc) API-эндпоинты queue pause/resume
записывают admin_audit + event queue.paused/resumed —Mini App и бот
теперь оставляют одинаковый след. Проверки: SQL-путь B5 прогнан на
scratch-БД production-схемы (pause/resume + аудит + readback); mysw_bot
pytest 78/78; deploy mybot:4a1ff72 running, TELEGRAM_API OK; код в
контейнере подтверждён. Полная замена на HTTP API возможна только при
расширении auth (service-токен) — отдельное решение владельца.
