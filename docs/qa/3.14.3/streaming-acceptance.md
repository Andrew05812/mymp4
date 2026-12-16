# 3.14.3 §5 — аудит логики стриминга + результаты всех слоёв

## §5 чек-лист аудита (таргетированный, код + существующие тесты)

| Аспект | Код | Вердикт |
|---|---|---|
| Range parsing (одиночный, suffix `bytes=-N`, unaligned) | `parse_range`: suffix → последние N байт; произвольные смещения | OK |
| Multi-range | редуцируется к ПЕРВОМУ диапазону (plain 206; плееры шлют одиночные) | OK (задокументировано) |
| Мусорный/чужой unit Range | игнорируется → 200 full (RFC 7233 §3.1 «MAY ignore») | OK |
| Partial/запредельные диапазоны | `start>=size` / `end<start` → RangeNotSatisfiable | OK |
| 416 | 416 + `Content-Range: bytes */size` | OK |
| 206 + Content-Range | `bytes start-end/total`, start/end из rng | OK |
| Content-Length | всегда `end-start+1` (даже для 200) | OK |
| HEAD | заголовки как у GET, тело не STREAM'ится (ранний return до sem) | OK |
| Лимит размера запроса | нет буферизации; весь ответ — поток; памяти O(чанк) | OK |
| Semaphore | acquire с 45s таймаутом → честный 503; release в `finally` генератора | OK |
| Освобождение sem при ЛЮБОМ завершении | clean/exception/GeneratorExit (обрыв consumer'а) — всё через finally | OK (тесты: stages 3143 exception+disconnect) |
| Закрытие итератора Telethon | `_close(it)` в finally (sync/async close) | OK (тест consumer-stop) |
| Клиентский disconnect | async-gen закрывается Starlette → finally → close; StreamIncomplete НЕ выбрасывается при GeneratorExit | OK |
| Exception во время transfer | ops `_gen`: generic except → лог + раннее окончание тела; StreamIncomplete → RE-RAISE (обрыв соединения) | OK |
| Тихое завершение с неверным Content-Length | невозможно: clean exhaustion с sent<total → StreamIncomplete; исключение propagates UNMASKED (finally не подменяет) | OK |
| Утечка итератора | закрыт на всех путях (3 теста) | OK |
| Бесконечные повторы | frontend tNetRetry one-shot (E1/E2/G); сервер не ретраит сам | OK |
| Ticket expiry | 401 → frontend перевыпуск (F) | OK |
| Закрытие preview | фаза J | OK |
| Несколько одновременных preview | семафор (default 6, env `MEDIA_STREAM_MAX`) | OK (лимиты НЕ менялись) |

**Вывод: продуктовых дефектов в стриминговом пути не найдено.**
Пороги конкурентности и smoke НЕ менялись. Изменения 3.14.3 в этом пути —
только диагностика (stage-имена) и явная семантика первого HTTP-байта.

## Три уровня доказательства (никогда не смешиваются)

| Слой | Артефакты | Доказывает | НЕ доказывает |
|---|---|---|---|
| Backend/генератор (pytest, FakeClient) | test_media_stream_3120 (route/Range/404/410/416/sem), test_stream_reliability_3140 (StreamIncomplete, обрыв, close), test_media_stream_20261211, test_fixture_iter_download_3142 (11 byte-exact), test_stages_3142/3143 | инварианты чанков/Range/закрытия/sem/stages | поведение браузера, реальный Telegram |
| Браузер (Playwright+Chromium поверх fixture_app) | e2e_3141_reliability A–J (+E3 NOT_TESTED) | реальный `<video>`: Range-запросы, 206/Content-Range, восстановление, watchdog, позиция | реальный Telegram (FakeClient под приложением) |
| Прод | зонды + stage-строки журнала | реальная задержка Telegram/DC, backend-этапы | локальные инварианты |

## Регресс слоёв после изменений 3.14.3

- pytest стриминговый набор: 76+ тестов зелёные (включая обновлённые
  stage-тесты с новыми именами);
- браузерный E2E: два полных прогона (test-evidence.md);
- прод: см. production-ttfb-analysis.md (доступность сервера в окно
  приёмки ограничена — честный статус там).