# 3.14.1 — Mini App Reliability (§4 задания)

## Испытания в реальном браузере (Playwright + CDP)

Полный набор — `tests/e2e/e2e_3141_reliability.py` (28/28, RC=0). Сценарии §4:

| Сценарий | Фаза | Итог |
|---|---|---|
| медленное соединение | C_slow_net (`slow_net_loaded`, ~6.3s под CDP-троттлингом 25KB/s + latency) | PASS |
| потеря сети посередине запроса | B_net_loss (`net_offline_banner`) | PASS |
| восстановление сети | B (`net_online_banner_hidden`, `net_online_tab_refreshed` — `online`-событие обновляет ACTIVE таб + каталог) | PASS |
| обрыв медиа | E_media_break (`media_break_recovery`) | PASS |
| stall видео-потока | G (`stall_watchdog_state` @1.2s hook, `stall_watchdog_recovers`) | PASS |
| истёкший media-ticket | F (реальный серверный 403, авто-перевыпуск) — см. streaming-acceptance.md | PASS |
| переключение таба во время запроса | H_tab_switch_editor | PASS |
| многократное открытие редактора | H (`editor_reopen_clean`) | PASS |
| закрытие превью | J (`close_pauses_video`, `close_stops_requests`) | PASS |
| много постов / длинная сессия | прогон фаз на одном fixture-app с инъектами; отдельного «long session» стресса с часами — НЕ проводилось (честно) | PARTIAL |
| конкурентные запросы | диагностический ring buffer фиксирует параллельные api-записи; отдельного стресс-теста N одновременных — не проводилось (честно) | PARTIAL |

Позиция видео при восстановлении: `_remountResuming` сохраняет `currentTime`
для трёх путей (ticket reissue, авто network-retry, ручной «Повторить»);
проверяется в E (media_break_recovery) — seek-и идемпотентны по Range.

## Диагностика клиента (ring buffer + отдельное представление)

- `window.tgvDiag` (index.html): bounded ring buffer, cap **120** записей.
  Обёртка `api()` пишет `{t, kind:'api', d: METHOD + путь-БЕЗ-query, s: status|'ERR', ms}`;
  `online`/`offline` → `{kind:'net'}`; stall/error→recover из плеера → свои
  kind-записи. **Никогда**: тела ответов, заголовки, initData, токены, пароли,
  query-строки (ticket вырезается вместе с query).
- Отдельное представление: вкладка «Монитор» → секция «Диагностика клиента»
  (`#tgvDiagBox`, строки `[data-testid="diag-row"]`), guarded для node-тестов.
- Browser E2E: `diag_recorded_net`, `diag_recorded_api`, **`diag_no_secrets`**
  (проверка содержимого буфера на отсутствие секретов/initData) — PASS.

## Что осталось за пределами (честно)

1. Часовая сессия / тысячи постов в одной вкладке — не прогонялось; ring
   buffer ограничен по построению (120 записей), утечка DOM-узлов не
   обнаруживалась при повторных открытиях (фаза H), но это не long-run тест.
2. Реальный Telegram Android WebView — BLOCKED_OWNER (приёмка владельца).
3. Видео-DOM error-пути в реальном нестабильном мобильном интернете —
   эмулированы CDP; реальная мобильная сеть — часть Android-приёмки.