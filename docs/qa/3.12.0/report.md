# 3.12.0 — Отчёт (задача: поиск по части текста + стриминг оригинальных видео)

Дата: 13.12.2026. Коммиты: `e4989ba` (модуль+тесты) → `5f87a0a` (app/frontend/docs) → `c0e5e65` (лог-фикс). Production mysw: `c0e5e65`, schema 12, `tg-video.service` active, NRestarts=0, healthz `telegram_connected: true`.

## 0. Результат

| Направление | Было (3.11.1, замерено в prod 12.12) | Стало (3.12.0, замерено в prod 13.12) |
|---|---|---|
| Поиск «СКИДЫВАЕ» (заглавные) | **0 результатов** (SQLite `LIKE` — ASCII-only lower) | **3 результата** = как строчные |
| Поиск «8837» (частичный номер) | **0** (только точный `origin_msg_id`) | **1** — №58837 |
| Поиск «58837» (точный номер) | 1, но без гарантии места | 1 — **первый** в выдаче (ранг 0) |
| Поиск «  видео » (пробелы) | 0 | 28 |
| Первые байты видео (холодный, 1 МБ слайс из 13.88 МБ) | **40.6 с** — ждал ПОЛНОЕ скачивание 6.29 МБ в кэш | **2.4–4.9 с** — качается только запрошенный Range, в кэш ничего не пишется |
| Видео №58837 (альбом, 2-е вложение) | JPEG-кадр вместо видео на части постов (фича 3.11.x) | видео всегда; кадр — только карточка (`/thumb`) |
| Отмена/seek | скачивание шло до конца | итератор закрывается; seek = новый Range-запрос |

## 1. Что изменено

**Поиск (направление A)**
- `app/core/db.py`: v12 — `posts.caption_l`, `posts.file_names_l` (+ Python-backfill: Unicode `lower()` + схлопывание пробелов; SQLite `lower()` ASCII-only — причина бага).
- `app/core/posts.py`: `norm_search_text`/`normalize_query`; write-path заполняет колонки; `_where_posts` — LIKE по `caption_l`/`file_names_l` + частичный номер через `CAST(origin_msg_id AS TEXT)`; `_search_order` — детерминированный ранж (точный id < точный caption < префикс < подстрока < имена файлов < часть номера; `ts DESC, id DESC`). `count_posts`/`list_posts` — один WHERE-билдер (инвариант §8.1).
- FTS5 сознательно НЕ использован: не умеет подстроку в середине слова и запросы <3 символов (требование задачи). Граничный масштаб: пересмотр при 50k+ постов (задокументировано в DATABASE.md).

**Видео (направление B)**
- `app/core/media_stream.py` (новый): `parse_range` (200/206/416/suffix/multi→first/malformed) + `telegram_range_stream` — Telethon `iter_download`/`_iter_download` (512 KB GetFile-чанки, обновление file-reference через `msg_data`, CDN), итератор **всегда** закрывается.
- `app/api/ops.py`: `GET /api/posts/{id}/media` для video/animation/video-note/document — стримит из оригинального файла Telegram только запрошенный слайс; `HEAD`-роут; MIME по расширению `file_name`; фото — прежний путь (ограниченный кэш 3.11.0); «JPEG вместо видео» удалён; фоновый генератор кадра сам качает через LRU-кэш. Тикет прежний (HMAC, TTL 900 с, привязан к `(post,pos)`, проверено: чужой pos → 401).
- `static/ui-posts.js`: одна авторе-выдача тикета при истечении; ручная кнопка повторной загрузки сохранена; debounce/AbortController не тронуты.

## 2. Проверки (локальные до деплоя + production после)

| Слой | Команда | Результат |
|---|---|---|
| Backend (Windows) | `.venv -m pytest -p no:warnings` | **493 passed, 2 skipped** (371 базовых + 122 новых/обновлённых) |
| Backend (Linux) | docker `mp4linux-base` `pytest -q` | **exit 0** |
| Frontend | `node --test tests/frontend/` | **23/23** |
| Browser E2E (фикстура) | `tests/e2e/e2e_3120_search_stream.py` (Playwright, живой сервер + реальные Range-замеры) | **18/18 ok:true** — поиск (частичный номер «42421»→№424211 первый, ЗАГЛАВНЫЕ = строчные, середина слова, no-match, без stale-мигания), видео decode+playback, **seek → Range bytes=1540096-**, album 2-е вложение сыграно **без полного скачивания** (transport-счётчик: только запрошенные байты), close/reopen — новый тикет |
| **Browser E2E (PRODUCTION)** | `tests/e2e/e2e_3120_prod_browser.py` — реальный фронтенд + реальный API + реальные данные (467 постов) через SSH-туннель, auth = валидный initData штатной подписью (Telegram.WebApp stub, SDK-скрипт блокируется) | **12/12 ok:true** — поиск: «58837» → пост 360 первым, «8837» → находит, «СКИДЫВАЕ» == «скидывае» (3 == 3); видео №58837 (13.88 МБ): decode + playback, **seek 75% → Range `bytes=10256384-`**, стриминг 206, capability-probe (200) клиентом не дособран (92 КБ из 13.88 МБ — первый байт не ждал полное скачивание), 0 JS-ошибок |
| E2E-регресс | `e2e_390/391/392/393` + `e2e_media_playback_20261211` | **ALL PASS / 0 failed** |
| Миграция v11→v12 | на КОПИИ prod-бэкапа (`/tmp/mig-test-3120`) | schema 12, integrity ok, 467 постов, `caption_l NULL: 0`, кириллица `'ВСЕ ОГРАНИЧЕНИЯ СНЯТЫ'→'все ограничения сняты'`, count==list |

Новые тесты: `tests/test_search_3120.py` (14: нормализация, ранж, частичный номер, имена файлов, короткие запросы 1–2 символа, миграция/backfill, speed-guard <500мс), `tests/test_media_stream_3120.py` (16: Range-матрица, точные байты, «только слайс» через транспорт-счётчик, без записи в кэш, cancel-закрытие итератора, 410/502/404, MIME, документ, фото-legacy, кадр-не-видео).

## 3. Деплой (только mymp4)

1. Бэкап: SQLite backup API (WAL-safe) → `/home/adelf/backups/tg-video/tg-video-20261213-043835-pre3120.sqlite3` (1.27 МБ, `integrity_check=ok`, schema 11, 467 постов) + архив кода `tg-video-code-pre3120-20261213-043835.tar.gz`.
2. `git pull --ff-only bd8dfa2 → 5f87a0a` (+ `c0e5e65` лог-фиксом).
3. `systemctl restart tg-video.service` → active, NRestarts=0, healthz ok.
4. Смоук на prod (валидный initData штатной подписью bot-token, секреты не выводились): **17/17 PASS** — search (точный/частичный номер, ЗАГЛАВНЫЕ кириллица, середина слова, no-match), тикет, Range 1 МБ (206, точные байты, TTFB 2.3–3.1 с), mid-file 5–6 МБ (206), 416 (`bytes */13884689`), HEAD (CL=13884689, Accept-Ranges, пусто), tail-слайс, `/thumb` (JPEG), тикет-привязка (чужой pos → 401, свой → 206 без initData, без auth → 401).
5. Журнал: `media STREAM first byte ... after Nms` / `COMPLETE ... bytes=N total=Xms` — только запрошенные слайсы; media-cache видео **не растёт** (577 МБ — прежний накопленный лимит).

## 4. Откат (готов)

- Данные: v12 — строгий надмножественник v11 (две additive-колонки). Быстрый откат: деплой кода `0c0eb44`/`bd8dfa2` поверх схемы 12 (v11-код колонки игнорирует) — данные не трогаются. Чистый: `ALTER TABLE posts DROP COLUMN caption_l/file_names_l` + `schema_version=11` (задокументировано в DATABASE.md).
- Бэкап БД + архив кода в п.3.1; откат службы — `git checkout <commit>` + `systemctl restart tg-video.service`.

## 5. Внешние инциденты (НЕ дефект 3.12.0, выше узла)

1. **Tailscale Funnel ingress (Frankfurt edge 185.40.234.55/.75/.198)**: с 13.12 ~03:16 MSK (по monitor v3 `state.json`, `since 2026-12-13T00:16:05Z` — **до** деплоя 3.12.0 в 04:45 MSK; к деплою отношения не имеет) TCP:443 открыт, но **TLS-рукопожатие висит** (ClientHello → timeout). Состояние зафиксировано двумя независимыми точками: (а) mysw (egress = VPS 84.54.56.81, Cloud.ru RU) — :443 timeout 20 с, :80 c Host-заголовком = **302 на всех 3 edge** (узлы живы); (б) **Cloudflare edge (Worker B — чистый reverse-proxy на этот ингресс, собственная сеть CF)** — :443 hang/timeout 15 с. Т.е. :443-TLS ингресса деградирует глобально, :80 живой. Сигнатура идентична инциденту 12.12 (отчёт `reports/2026-12-12-mymp4-incident-1028-funnel-ingress.md` в gmktec-infra): локальное устранение невозможно и не выполнялось, восстановление автоматическое. Из tailnet (MagicDNS hairpin) SPA открывается — это НЕ доказательство публичной доступности (ловушка §6 мастер-документа). **Отслеживание:** `funnel-monitor.timer` (mysw, 30 мин) — текущее состояние `TLS_INTERFERED` (консервативная классификация v3: edge жив на :80, :443 обрезан), `origin=ORIGIN_OK`, `media_ok=true`; возврат в `OK` подтверждается только при media OK. Контроль восстановления: `cat /home/adelf/.funnel-monitor/state.json` на mysw + `curl --resolve mysw.taildbba3c.ts.net:443:<edge из 1.1.1.1>` → 200 + `ui-posts.js?v=3.12.0`.
2. **Flowseal MTProxy (127.0.0.1:1443)**: ~05:02–05:15 — цикл reconnect каждые ~10 с («0 bytes read on 4 expected»); лог контейнера `tg-ws-proxy-test`: `DC2 WS pool unavailable → CF worker fallback → TimeoutError → no fallback` — т.е. egress mysw в Telegram DC2 и в Cloudflare на тот момент деградировал (Workers.dev из mysw тоже вис). В «хорошие окна» стриминг стабилен (смоуки 17/17 дважды). Flowseal — общая инфраструктура, не трогался по политике.

После восстановления публичного ingress повторить: `curl --resolve mysw.taildbba3c.ts.net:443:<edge из 1.1.1.1>` → 200 + `ui-posts.js?v=3.12.0`.

## 6. Приёмка владельцем (Telegram Android)

Сценарий — `docs/qa/3.12.0/android-acceptance.md`: поиск (8 шагов, включая регистр и частичный номер), видео №58837 (2-е вложение альбома: быстрый старт, пауза, seek на 75%, close/reopen, смена Wi-Fi/LTE), карточки одиночных видео (кадр ≠ видео). **Итоговая приёмка по ТЗ считается пройденной только после него** — браузерные E2E его не подменяют.
