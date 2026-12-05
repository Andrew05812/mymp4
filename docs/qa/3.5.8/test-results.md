# 3.5.8 — Результаты тестов

## Автоматизированные (Windows)

| Сбор | Команда | Результат |
|---|---|---|
| Python (полный) | `.venv/bin/python -m pytest` | **143 passed** (было 136; +7 album) |
| Processor (альбомы) | `pytest tests/test_processor.py` | **15 passed** (6 новых album + 2 single-regression) |
| Frontend Node | `node --test tests/frontend/` | **19 passed** |
| E2E (Chromium, /qa + ui-ops.js) | `tests/e2e/e2e_358_album.py` | **12/12** |
| Fake Sink matrix | `tests/album_matrix.py` | DUP→ok (см. matrix) |
| D-357-1 scratch (production wiring) | живой прогон | 1 событие на переход |

## P1 (D-357-1) — повторная проверка
- pytest **136** (до album-тестов), scratch: create=1 / live no-op / dead=1 /
  reclaim=+1, **0** `video.delivery_failed`. Production wiring: один общий
  `event_log`. WAL-aware backup ok. **Deploy выполнен** → production `a0dd060`.

## P2 (альбомы) — регресс-тесты
- `test_album_full_success_delivers_once`
- `test_album_error_marks_unknown_no_blind_resend`
- `test_album_partial_failure_no_duplicate_anchor`
- `test_album_unknown_result_no_unconditional_retry` (+ `claim()==[]`)
- `test_album_floodwait_is_retry_not_unknown`
- `test_single_video_unaffected_by_album_fix`
- `test_single_video_transient_still_retry`

## Честная классификация уровней проверки
- **Локальный pytest (Windows)** — реальный код + реальный SQLite. ✅
- **Fake Telethon Sink** — управляемая имитация Telegram (server-side truth).
  **НЕ** реальный Telegram. ✅
- **Frontend (node --test)** — `ui-logic.js` (19/19); `ui-ops.js` проверен
  `node --check` + E2E-рендером (не покрыт node-тестами напрямую). ✅
- **E2E (Chromium)** — реальный рендер Mini App / функций ui-ops.js. ✅
- **Production healthchecks** — реальные. ✅
- **Настоящий Telegram-клиент / живая доставка** — **нет** (автономный прогон;
  production не тестовая среда; тестовые отправки не выполнялись).
