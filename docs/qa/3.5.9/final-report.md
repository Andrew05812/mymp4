# 3.5.9 — Итоговый отчёт (mymp4)

## A. Результат
**DEPLOYED.** D-357-2 развёрнут в production штатным механизмом, без потери
данных, без restart loop.

## B. Изменения
- **D-357-2**: при **неопределённом** результате отправки альбома (timeout/crash
  после фиксации Telegram; запрос не подтверждён) приложение больше **не делает
  слепой повторной отправки anchor** → нет дубля у пользователя. Вместо этого:
  - `FloodWait` → `retry_wait` (запрос отклонён до доставки — retry безопасен);
  - любое другое исключение → `delivery_unknown` (честная неопределённость);
  - повтор только явным «Отправить ещё раз» (`verify_and_retry`);
  - `claim()` не авто-реклаймрует `delivery_unknown` (нет зацикливания).
- **Runtime-файлы**: `app/core/processor.py`, `static/ui-ops.js`.
- **Коммиты**: `55a7c96` (фикс+тесты), `6a3ffb4` (docs). Production:
  `a0dd060 → 6a3ffb4`.
- **Миграции БД: нет.**

## C. QA (фактическое, Windows)
- **pytest: 143 passed** (локально и в production).
- **Node.js: 19 passed** (`tests/frontend/`).
- **E2E: 12/12** (`tests/e2e/e2e_358_album.py` — History/Queue display).
- **Fake Telethon Sink матрица** (server-side truth):
  - full_success → succeeded, anchor 1x, no dup;
  - error_before / partial_success / unknown_result / crash_after_send →
    `delivery_unknown`, **anchor ≤1x, NO DUP**;
  - каждый ошибочный сценарий: 1 `video.retry` (status=delivery_unknown),
    0 `delivery_failed`, 0 `delivered`.
- Одиночное видео: `test_single_video_unaffected_by_album_fix`,
  `test_single_video_transient_still_retry` — pass.
- Явный повтор: `mark_unknown` → `claim()==[]` (нет auto); `verify_and_retry` →
  pending → `claim()` (оператор-инициировано).

## D. Production
- Исходный commit: **`a0dd060`**; итоговый: **`6a3ffb4`**.
- `tg-video.service`: **active**, PID **`835855`**, **NRestarts 0**.
- `/healthz`: `{"status":"ok","telegram_connected":true}`.
- Worker: "Queue worker started (parallel=2)".
- Очередь: **519** (515 succeeded, 4 dead_letter) — сохранена.
- Ошибки после deployment: **нет** (только предсуществующее benign
  `python-socks not installed`).

## E. Backup и rollback
- Резервная копия: `/home/adelf/backups/tg-video/backup-3.5.9-pre-deploy-20261205-114434.db`
- `integrity_check`: **ok**; `schema_version`: **6**; size 532480; 13 таблиц;
  queue 519; events 1640.
- Rollback commit: **`a0dd060`** (PID `811318`). Процедура:
  `git checkout a0dd060 -- app/core/processor.py static/ui-ops.js` +
  `systemctl restart tg-video.service`. **Без restore БД** (нет миграции).
  Подготовлена.

## F. Ограничения (что НЕ проверялось)
- **Реальная доставка в Telegram** — **не проверялась** (тестовые отправки не
  выполнялись; production не использовался как тестовая среда).
- **Настоящий Telegram-клиент / живая сеть** — нет; проверка на локальном
  Fake Telethon Sink (эмуляция, server-side truth).
- Классический «частичный успех по элементам альбома» — **не воспроизводимость**
  (Telethon 1.46 использует один атомарный `SendMultiMediaRequest`). Не
  утверждается, что Telegram гарантирует абсолютную атомарность во всех
  обстоятельствах; подтверждённый путь дубля — **неопределённый результат** +
  слепой повтор (устранён).
- Frontend `ui-ops.js` покрыт `node --check` + E2E-рендером, но не отдельными
  node-тестами.
- 2 предсуществующих ruff-предупреждения в `app.py` (I001, F401) — не исправлены
  (не из 3.5.9, не-блокирующие).

## G. Следующие действия
- Обязательных дополнительных шагов **нет**: D-357-2 выпущен, production
  healthy, данные сохранены.
- (Необязательно, по усмотрению) в отдельной итерации — починить 2
  предсуществующих ruff-предупреждения в `app.py` (I001, F401), если захочется
  чистого `ruff check`.
