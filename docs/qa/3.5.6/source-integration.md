# 3.5.6 — Связка источника: Бот ↔ Mini App (P2)

> Итерация 3.5.6. Проверка **единого управления источниками** между ботом
> (`mysw_bot`) и Mini App (`mymp4`).

## Ключевая проверка: общая схема `source_pause`

Оба интерфейса управляют **одной и той же** таблицей `source_pause` в одной и той
же БД tg-video (`/home/adelf/projects/tg-video/data/data.db`):

```
source_pause(
    source_id INTEGER PRIMARY KEY,
    paused_at REAL NOT NULL,
    resume_at REAL,          -- NULL = бессрочная пауза
    reason TEXT
)
```

### Что пишет бот (production, `mysw_bot/bot.py`, `tgv_source_set_paused`)
```sql
INSERT INTO source_pause(source_id, paused_at, resume_at, reason)
VALUES(?, now, <until>, 'mysw_bot')
ON CONFLICT(source_id) DO UPDATE SET resume_at=excluded.resume_at,
                                     reason=excluded.reason;
-- resume: DELETE FROM source_pause WHERE source_id=?
```
Бот дописывает строку в `admin_audit` **в той же транзакции** и проверяет
результат повторным чтением (честный `False` при любой ошибке). Бот пишет
**на хост** (через `host_run_json` → SSH на `mysw`), т.к. не имеет HTTP-auth Mini App.

### Что пишет Mini App (`app/core/pause.py`, `PauseStore`)
```python
pause(sid, until=..., reason=...)  # та же SQL: source_id, paused_at, resume_at, reason
unpause(sid)                       # DELETE FROM source_pause WHERE source_id=?
```

### Общий инвариант состояния
`paused = (строка существует) AND (resume_at IS NULL OR resume_at > now)` —
**идентична** в боте (SQL-выражение в `tgv_sources_all`) и в Mini App
(`PauseStore.is_paused`). Ленивое истечение (`resume_at <= now` → не активна)
тоже общее.

## Важно: исправление методологии (честность)

Первоначальный локальный тест P2 использовал **неверную** SQL-вариацию бота
(колонки `pause / until_ts / pause_reason / meta`), которых **нет** в реальной
схеме. После сверки с production:
- реальная схема `source_pause` = `source_id, paused_at, resume_at, reason`;
- реальный бот пишет `resume_at` + `reason='mysw_bot'`.

Тест **переписан на реальную production SQL** (`tests/e2e/p2_xiface_local.py`)
и прогнан на **реальной схеме** (через `app.core.db.Database`) с **реальным**
`PauseStore` и **verbatim** bot-SQL.

## Переходы (12/12 PASS)

| # | Сценарий | Результат |
|---|---|---|
| T1 | бот пауза 1ч → Mini App видит (`resume_at` + `reason='mysw_bot'`) | ✅ |
| T2 | Mini App пауза 6ч → бот видит | ✅ |
| T3 | бот меняет срок на 12ч → Mini App видит новую дату | ✅ |
| T4 | Mini App меняет срок на 24ч → бот видит новую дату | ✅ |
| T5 | бот resume → Mini App видит активен | ✅ |
| T6 | Mini App бессрочная пауза → бот видит активную (resume_at NULL) | ✅ |
| T7 | истечение → обе стороны видят активен (ленивое) | ✅ |
| audit | обе операции записаны в `admin_audit` (`source.pause`/`source.resume`) | ✅ |
| re-pause | `paused_at` не меняется, `resume_at` обновляется (бизнес-правило) | ✅ |
| expired-not-active | просроченная пауза **не** показывается активной (обе стороны) | ✅ |

## Е2Е-доказательство через UI Mini App
- Бот пишет паузу 1ч на реальном источнике fixture → в списке источников Mini App
  появляется бейдж **`⏸ до HH:MM`** (скриншот `cross_p5_sources_paused_390.png`).
- Это **реальный** рендер UI (Chromium, `/qa`-маршрут с валидным Telegram initData).

## Вывод
Управление источниками **действительно единое**: одна схема, одна таблица,
общие семантики паузы/истечения/аудита. Бот и Mini App согласованы по всем
переходам. **Дефектов согласованности не найдено** (после коррекции методологии
проверки на реальной схеме).
