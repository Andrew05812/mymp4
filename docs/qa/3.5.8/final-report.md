# 3.5.8 — Итоговый отчёт (mymp4)

## 1. Фактические HEAD
- **mymp4** local == origin/main: `a0dd060` (до 3.5.8) → после: коммиты album-fix + docs.
- **mysw_bot** local == origin/main == `9d5ce38` — **без изменений** (бот в 3.5.8 не
  менялся; искусственных коммитов не создавал).

## 2. Production commit до/после
- До: **`e5a8e30`**.
- После (D-357-1): **`a0dd060`** — выпущен штатным механизмом.

## 3. WAL-aware backup
- SQLite online backup API → `/home/adelf/backups/tg-video/backup-3.5.8-pre-d3571-20261205-083244.db`.
- size 524288, `integrity_check` ok, schema **v6**, 13 таблиц, queue **516**
  (512 succeeded, 4 dead_letter), events **1629**, копию можно читать.

## 4–6. Deployment D-357-1 + состояние
- Штатный (`docs/DEPLOYMENT.md`): pull → compileall → **pytest 136** → restart.
- `tg-video.service`: **active**, PID `811318`, **0 restarts**.
- `/healthz`: `{"status":"ok","telegram_connected":true}`; worker "parallel=2".
- Очередь **сохранена** (516), журнал **без ошибок**.

## 7. Результат повторной проверки D-357-1
- pytest **136**; scratch (production wiring): create=1, live no-op, dead=1,
  reclaim=+1, **0** `video.delivery_failed`; один общий `event_log`.
- D-357-1 подтверждён как работающий код в production.

## 8. Анализ реального поведения Telethon
- Telethon **1.46.0**: `send_file(list)` → `SendMultiMediaRequest` — **один
  атомарный** батч-запрос. Частичной доставки элементов **нет**.
- Дубль возможен при **неопределённом** результате (timeout/crash).
  Подробнее: `album-delivery-analysis.md`.

## 9. Матрица Fake Telethon Sink
- До: unknown/crash/partial → **anchor 2x (DUP)**. После: все → `delivery_unknown`,
  anchor ≤1x, **нет DUP**. `album-failure-matrix.md` + JSON.

## 10. D-357-2: подтверждение / опровержение
- **Подтверждён** как реальный риск: неопределённый результат + слепой fallback
  на `_send_single(anchor)` → дубль. Классический «частичный успех по элементам»
  **не воспроизводимость** (атомарность) — это важно для честности.

## 11. Исправления и первопричины
- **D-357-2**: `_send_album` `except` → `delivery_unknown` (FloodWait → retry);
  **без** слепого resend anchor. Первопричина: безусловный fallback без проверки
  доставки. См. `album-delivery-fix.md`.
- **P3 UX**: история различает `video.retry`+`delivery_unknown`
  («Доставка не подтверждена» + ручная подсказка) от авто-retry. См.
  `history-queue-ux.md`.

## 12–13. Regression / frontend / E2E
- pytest **143** (было 136; +7 album + 2 single-regression). Frontend Node **19**.
  E2E 358 **12/12**. Одиночное видео **не сломано**.

## 14. Скриншоты History/Queue
- `history-delivery-unknown_390.png`, `history-delivery-unknown_768.png`,
  `queue-delivery-unknown_390.png`.

## 15. Коммиты / GitHub
- mymp4 → origin/main: (1) album-delivery-fix, (2) docs+tests. `ls-remote` подтверждён.
- mysw_bot — без изменений.

## 16. Production deployment новых исправлений (альбомы)
- **Не развёрнут в production** — по заданию §17: новый фикс альбомной доставки
  выпускается **отдельно** после полного regression/backup/rollback. Он локально
  проверен (143/19/12/12), покрыт тестами, без миграции схемы. Production остаётся
  на **`a0dd060`** (D-357-1) в рабочем состоянии.

## 17. Оставшиеся ограничения (честно)
- **Настоящий Telegram-клиент / живая доставка** — нет (автономный прогон).
- Новый альбомный фикс **закоммичен/пушнут, но НЕ развёрнут** в production —
  требует отдельного подтверждённого deploy (можно по команде пользователя).
- 2 предсуществующих ruff-предупреждения в `app.py` (I001, F401) — не исправлены
  (не-блокирующие, не из 3.5.8).
- Frontend `ui-ops.js` покрыт `node --check` + E2E, но не отдельными node-тестами.

## Главное правило — выполнено
**Ни один элемент, достоверно доставленный, не отправляется повторно из-за
ошибки остальных. Если результат неизвестен — система честно показывает
`delivery_unknown` и даёт безопасный ручной повтор, а не создаёт дубликаты.**
