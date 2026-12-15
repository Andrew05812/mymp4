# 3.14.1 — Streaming Acceptance (§5 задания: реальное видео)

Цепочка: Telegram → Telethon → backend Range → HTTP 206 → HTML `<video>` →
playback. Требование задания: **unit-тесты генератора отделяются от browser-
испытаний и не выдаются друг за друга.** Ниже два независимых слоя.

## Слой 1 — generator unit/integration (pytest, без браузера)

`tests/test_stream_reliability_3140.py` (10 тестов, 3.14.0, регрессия зелёная):

- `parse_range`: single/multi/suffix/невалидные/416-границы;
- `telegram_range_stream`: точное посимвольное сравнение full-range
  multi-chunk и middle-range контента (после фикса fake'а 3.14.0, который
  возвращал кумулятивные префиксы вместо секвенциальных чанков);
- `StreamIncomplete`: честная ошибка на clean-but-shorttransfer (симптом prod
  freeze), реальные ошибки транспорта не маскируются;
- семафор `MEDIA_STREAM_MAX` (default 6): 45s wait → 503, слот освобождается
  включая брошенные стримы.

Дополнительно 3.14.1: `_TICKET_TTL` стал env-настраиваемым
(`MEDIA_TICKET_TTL`, default 900) — инфраструктура для слоя 2.

## Слой 2 — browser-испытания реального плейера (Playwright + CDP)

`tests/e2e/e2e_3141_reliability.py`, реальный fixture-app + реальный фронтенд
в Chromium, реальный видеофайл 640x480 8s VP8. Итог прогона: **28/28, RC=0**
(verdict `qa-artifacts/3141/browser_e2e_verdict.json`).

| Требование §5 | Фаза | Механизм доказательства | Результат |
|---|---|---|---|
| первый байт до полной загрузки | I_first_byte | троттлинг CDP (25KB/s), замер `responsestart`/`loading` vs полнота | `first_byte_before_full` PASS |
| корректные Range-ответы | (слой 1) + D | API-тесты 206/416 + браузер получает 206 на seek | PASS |
| seek → НОВЫЙ Range-запрос | D_seek_range | CDP-троттлинг до загрузки + seek при readyState≥1 (иначе Chromium играет из буфера) | `seek_new_request`, `seek_playback_alive` PASS |
| reconnect сохраняет позицию | D/E | `_remountResuming(v, at)` — общий re-mount для ticket reissue / network recovery / ручного «Повторить»; Range GET идемпотентен; currentTime восстанавливается | browser E2E + unit |
| неполная передача ≠ успех | (слой 1) | `StreamIncomplete` тесты | PASS (10/10) |
| параллельные зрители не исчерпывают ресурсы | (слой 1) | семафор MEDIA_STREAM_MAX + 503 | PASS (unit) |
| закрытие плейера освобождает ресурсы | J_close_stops | пауза после close + отсутствие новых media-запросов | `close_pauses_video`, `close_stops_requests` PASS |
| **истёкший тикет → реальный 403 → авто-перевыпуск** | F_ticket_expiry | **вторая fixture с `MEDIA_TICKET_TTL=6`**: тикет реально истекает на сервере; троттлинг + seek → реальный Range-запрос со старым тикетом → серверный 403 → Chromium media error → обработчик приложения перевыпускает тикет (настоящий POST /media-ticket) → восстановление | `ticket_auto_reissue` PASS (old≠new ticket) |
| media break посередине | E_media_break | обрыв + восстановление | `media_break_recovery` PASS |
| stall watchdog → честное состояние | G_stall_watchdog | route hold всех media-ответов (0 байт) + событие `waiting` на реальном элементе; логика watchdog — код приложения (`__tgvStallMs` hook=1.2s) | `stall_watchdog_state`, `stall_watchdog_recovers` PASS |

## Честные оговорки

1. **Chromium буферизует**: для полностью загруженного малого файла повторный
   `load()`/смена query не генерируют запрос (probe: networkState IDLE).
   Поэтому seek-доказательства делаются под CDP-троттлингом, а реальный 403
   тикета — через истёкший на сервере тикет (фаза F), а не подделку ответа.
2. В фазе G событие `waiting` диспатчится на реальном элементе (Chromium не
   всегда эмитит `waiting` для загрузки, которая не стартовала); сама логика
   watchdog (onwaiting → таймер → честное состояние → снятие) — код приложения.
   Реальный сетевой обрыв в середине playback доказан фазой E.
3. Параллельные зрители доказаны на уровне семафора (unit), не 10 реальными
   браузерами — масштабное нагрузочное браузерное испытание не проводилось.
4. Реальный Android WebView рендеринг/авто-восстановление — BLOCKED_OWNER
   (реальный Telegram на Android), сценарий в `docs/qa/3.13.0/android-acceptance.md`.

## Изменённые файлы (этот слой)

- `app/api/ops.py` — `MEDIA_TICKET_TTL` env knob (default 900, поведение prod
  не изменено).
- `static/ui-posts.js` — `_remountResuming`, stall hook, diag-события.
- `tests/e2e/e2e_3141_reliability.py` — браузерный слой (28 проверок).