# 3.5.6 — Результаты тестов

## Автоматизированные (Windows, локально)

| Сбор | Команда | Результат |
|---|---|---|
| Python (полный) | `.venv/bin/python -m pytest` | **133 passed** (было 130; +3 регресс-теста P4) |
| Frontend | `node --test static/*.test.js` | **19 passed** (без изменений, регрессия) |
| P2 cross-interface (реальная схема) | `tests/e2e/p2_xiface_local.py` | **12/12 PASS** |
| E2E UI (Chromium v1124, fixture :8091) | `tests/e2e/e2e_356.py --port 8091` | **6/6 PASS** |

## E2E 356 — шаги (6/6)
1. ✅ fixture seed (my src: retry=1, dead_letter=1, delivery_failed=0)
2. ✅ P5 скриншоты (6 вкладок × 2 темы @390 + 768/desktop)
3. ✅ P4 История: retry → «Повтор отправки»
4. ✅ P4 История: lost → «Видео потеряно»
5. ✅ P4 инвариант: временный сбой = 1 retry, 0 delivery_failed
6. ✅ cross-interface: бот-пауза 1ч → бейдж «до HH:MM» в списке Mini App

## P2 cross-interface — шаги (12/12)
T1 бот 1ч→MA · T2 MA 6ч→бот · T3 бот 12ч→MA · T4 MA 24ч→бот ·
T5 бот resume→MA активен · T6 MA бессрочная→бот активна ·
T7 истечение→обе стороны активны · audit (pause+resume) ·
re-pause (paused_at сохранён, resume_at обновлён) · expired-not-active (обе).

## Честная классификация уровней проверки
- **Локальный pytest** (133) — реальный код приложения + реальный SQLite.
- **P2 локальный** (12) — реальный `PauseStore` + реальная bot-SQL + реальная схема.
- **E2E UI** (6) — реальный рендер Mini App (CSS/JS) в Chromium.
- **Производство** (в 3.5.6 **не** менялось mymp4-кодом — исправление P4 локально;
  развёртывание 3.5.5-фич бота уже в production, см. mysw_bot/production-deployment.md).
- **Не** делалось: ручные нажатия в реальном Telegram-клиенте (автономный прогон).
