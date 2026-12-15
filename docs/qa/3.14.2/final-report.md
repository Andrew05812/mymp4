# MYMP4 3.14.2 — финальный отчёт

Ветка `fix/3.14.2-targeted-reliability` → `main` = `57aa349` (origin/main).
Prod: развёрнуто, служба активна, NRestarts=0, `v=3.14.2`,
`healthz` ok, `telegram_connected: true`.

## Таблица исправленных дефектов

| # | Дефект | Доказательство дефекта ДО | Коммит | Доказательство ПОСЛЕ |
|---|---|---|---|---|
| 1 | `entities_for_send` валидировала офсеты в code points; Telegram — UTF-16 (валидный bold(10,3) отклонялся, половинный офсет (7,1) проходил) | исполняемая проба `"Привет 🌍 мир"` | `08da8bf` | `tests/test_entities_utf16_3142.py` 23/23 на реальных `telethon.tl.types`; 4 пути отправки |
| 2 | `FakeClient.iter_download` отдавал кумулятивный префикс вместо чанков | чтение кода фикстуры + проба потребителя | `949bcac` | 11/11 точных побайтовых сравнений; семантика `limit`=число-чанков проверена по установленному Telethon (`RequestIter` «limit is the total amount of items») и по вызову `_open_iter` |
| 3 | Ticket-ветка плеера теряла позицию (`removeAttribute('src')` вместо `_remountResuming`) | чтение `static/ui-posts.js` | `be2973b` | E2E `ticket_position_preserved` (7.6s→7.6s), фаза F |
| 4 | Браузерные E2E: слабые ассерты (см. e2e-quality-review.md) | аудит 41 чека | `623f01d` | 41/41 RC=0 **два прогона подряд** (стабильность) |
| 5 | TTFB без разбивки по этапам | прод-пробы 15.6–24.3s (смоук 3.14.1) | `fd03f03` | stage-таймлайн + зонды до/после деплоя; вердикт **ENVIRONMENT_DEGRADED** (production-ttfb-analysis.md) |
| 6 | Argon2id «на бумаге»: `argon2-cffi` отсутствовал в зависимостях — реальный хеш PBKDF2-fallback | прод-проба: `ModuleNotFoundError` | `d250340` | `argon2-cffi 25.1.0` на проде; `$argon2id` префикс; legacy PBKDF2 проверяется; 42/42 тестов |

## Разделение слоёв стриминга (требование §11)

- **Генератор (юнит):** 11 chunk-тестов + 3 stage-теста + существующие 58 —
  pytest, FakeClient. НЕ доказывает браузер/Telegram.
- **Браузер:** 41/41 Playwright (D: строгий Range; E: реальный 401 → автовосстановление;
  F: реальный истёкший тикет TTL=6 → 401; G: естественный watchdog 8KB/s +
  синтетика с честным ярлыком). НЕ доказывает реальный Telegram.
- **Прод:** зонды + stage-строки журнала. Единственный слой реального Telegram.

## Entities UTF-16 — доказательство (коротко)

См. entities-acceptance.md. Ключ: UTF-16-границы + запрет офсетов внутри
суррогатной пары; passthrough только byte-identical; сущности не мутируются.

## Числа прогонов

| Прогон | Результат |
|---|---|
| Windows pytest | **628 passed, 2 skipped** (310s) |
| Linux Docker pytest | **EXIT=0** |
| node frontend | **48/48** |
| Браузерный E2E | **41/41 RC=0 × 2 прогона**, phase_errors=[] |
| Парольный набор | **42/42** (Argon2id активен) |
| Прод TTFB-зонд (до деплоя) | 8/8 probes, TTFB p50≈6.0s, p95≈9.6s, range 1.6–9.6s |

## Git и деплой

- Коммиты ( chronологически): `08da8bf` → `949bcac` → `be2973b` → `623f01d`
  → `fd03f03` → `d250340` → `57aa349` (docs + version 3.14.2).
- Push: `1486804..57aa349 main -> main` (fast-forward, без force).
- Бэкапы: `tg-video-20261216-004637-pre3142.sqlite3` (integrity ok, schema
  13, queue 988, posts 669) + `tg-video-code-pre3142-20261216-004637.tar`.
- Prod: `git pull --ff-only` → `57aa349`; `pip install argon2-cffi>=23`
  (25.1.0); restart; healthz ok; `v=3.14.2` в index.html; NRestarts=0.
- Откат (при необходимости): `git checkout 1486804 && sudo systemctl restart
  tg-video.service` (schema v13 без миграций в 3.14.2 — совместимо в обе
  стороны); данные не трогаются.

## Остаточные риски и незавершённое (честно)

1. **Flowseal/Telegram деградация во время пост-деплой-окна**: после
   рестарта прокси рвал соединение постоянно (26 обрывов/6 мин, 17/3 мин,
   59/10 мин). Пост-деплой TTFB-зонд (3 попытки, таймаут до 90s),
   workflow E2E и смоук на момент отчёта — **NOT_TESTED
   (ENVIRONMENT_DEGRADED)**. Приложение при этом здоровое (healthz,
   telegram_connected=true после каждого обрыва — Telethon переподключается
   сам). Повторить по стабилизации прокси: зонд
   `qa-artifacts/3142/probe_ttfb_3142.py` (строки `stages=` в журнале —
   окончательная разбивка Telegram/backend), workflow E2E
   (`tests/e2e/e2e_3130_workflow_prod.py`, видео-пост 664, не 360) и
   смоук; initData перегенерировать (`auth_date` устаревает → 401).
2. Порог смоука `range 1MB TTFB < 8s` НЕ изменён; перенастройка —
   отдельное решение владельца на данных production-ttfb-analysis.md.
3. FR-11 (второй аккаунт) и Android WebView приёмка — BLOCKED_OWNER.
4. worker B (Cloudflare TLS) — внешний инцидент, не чинился (по правилам).
5. Предупреждение `python-socks is not installed` в журнале Telethon —
   предсуществующее (было и в 3.14.1), вне diff 3.14.2; отмечено как
   наблюдение, не менялось.
6. Прод-пароль никогда не задавался → миграция хешей не требовалась;
   первый установленный пароль (когда владелец его задаст) будет Argon2id.