# 3.13.0 — Deployment Report (production mysw)

Дата: 14.12.2026 (08:30–09:10 UTC). Версия: **3.13.0 @`243913b`** (production).
Предыдущая: 3.12.0 @`17bb8609`.

## 1. Бэкап (до deploy)

| Артефакт | Путь | Проверка |
|---|---|---|
| DB (WAL-safe online backup, сервис работал) | `/home/adelf/backups/tg-video/tg-video-20261214-083314-pre3130.sqlite3` | `integrity_check=ok`, 544 поста, meta schema_version=12 |
| Код (git archive @`243913b` — точный HEAD deploy) | `/home/adelf/backups/tg-video/tg-video-code-pre3130-20261214-084857.tar` | 62 MB, git archive (без .venv/data/.env) |

## 2. Миграция v12→v13 на КОПИИ (до deploy)

Копия бэкапа → `app.core.db.Database(conn)` → авто-миграция:
- `source_accounts`, `forwarded` — созданы;
- `posts.caption_explicit`, `posts.caption_original` — добавлены (backfill:
  caption_original=caption; 23 NULL = посты без подписи — ожидание, не дефект);
- `queue.topic_id` — добавлена (NULL);
- `meta schema_version` 12 → 13; `integrity_check=ok`; 544 поста сохранены.

Производительность поиска на production-данных (544 поста) после миграции:
- q=видео: 1.0 ms (31 строка); q=58837: 0.2 ms; 3 запроса: медиана 3.2 ms.

## 3. Deploy

1. `git pull --ff-only` → `243913b` (чистое дерево, только .env runtime-файлы).
2. `sudo systemctl restart tg-video.service` → **active, NRestarts=0**.
3. Health: `{"status":"ok","telegram_connected":true}` (MTProxy 1443,
   session авторизован, user_id=9014542875).
4. Версия: `app.__version__ == 3.13.0`; DB schema 13.

## 4. Prod smoke (`qa-artifacts/3130/smoke_prod_3130.py`) — **26/26 PASS**

Регрессия 3.12.0 (17 проверок):
- поиск: полный номер 58837 первым (4 ms), частичный 8837→№58837,
  СКИДЫВАЕ==скидывае (3==3), «видео»=31, no-match=0;
- стриминг: 206 точные байты, TTFB 2.0–4.8 s (1 МБ слайс), mid-file slice,
  416 `bytes */13884689`, HEAD CL+Accept-Ranges, tail slice,
  ticket привязан к (post,pos) (чужой pos → 401), без auth → 401,
  thumb JPEG 32 KB.

Новое 3.13.0 (9 проверок):
- v13-поля в строках поста (`caption_explicit`/`caption_original`);
- explicit caption: сохранение → `caption_explicit=1`;
- **preview==send**: `GET /api/posts/{id}` рендерит «Смоук 11.12.2026: …»
  (дата реальная, плейсхолдеров нет) — на живом посте №58837 (безопасно
  восстановлено исходное состояние, explicit=0);
- невалидный `caption_mode` → 422 (лексикон T1.2);
- `GET /api/topics/{id}/activity` → 200 (delivered_count/error_count/recent_…);
- строки очереди несут `dest_topic_name`/`dest_topic_id` (T9.3);
- `GET /api/posts/{id}/queue-tasks` → 200 (T10.3);
- параллельная регенерация кадра: **200 + 409** (T6.3 guard работает).

## 5. Публичная доступность

- Funnel ingress (true external observer, VPS 84.54.56.81, текущие публичные
  edge 185.40.234.55/.75/.198 через DNS 1.1.1.1): **200 на всех трёх edges**,
  SPA отдаёт `ui-logic.js?v=3.13.0`. Monitor: state OK. **Публичный путь
  полностью работает.**
- ⚠️ **Worker B** (`tg-video-proxy.…workers.dev`): **TLS handshake HANG/EOF**
  (TCP open; TLS `unexpected eof`; одинаково с VPS и с mysw; контрольные
  запросы к api.cloudflare.com и cloudflare.com с тех же узлов — 301/200 за
  <1 c). Внешний Cloudflare-инцидент по этому Worker-имени (повторяется с
  12–13.12), не mymp4 (Worker-код не тронут; Funnel-origin отвечает).
  Повторная проверка Worker B — в ближайшей сессии.

## 6. Ongoing-состояние

- `tg-video.service` active, NRestarts=0, `telegram_connected=true` (09:10 UTC).
- **Production browser E2E: ВЫПОЛНЕНО (12/12 OK, RC=0)** — реальный
  production index.html (v=3.13.0) + реальный API + реальные данные (544 поста)
  через SSH-туннель 127.0.0.1:18080 → mysw; auth = валидный signed initData
  (TTL, удалён с сервера и локально после запуска, в репозиторий не попадал):
  `app_loaded`, `search_full_number_first`, `search_partial_number`,
  `search_upper_cyrillic_parity`, `album_video_decoded`, `album_video_played`,
  `seek_issued_new_range_start_gt_0` (seek 75% → новый Range со стартом > 0),
  `player_used_range_protocol`, `streaming_used_206`,
  `probe_not_fully_downloaded` (200-проба НЕ докачана полностью),
  `no_page_errors`, `preview_closed`. Контрольный пост №58837 (альбом,
  видео pos=2, 13.88 МБ).
  Публичный путь через Worker B в эту сессию недоступен (внешний инцидент),
  поэтому browser E2E шёл напрямую к origin — это сильнее: реальные данные и
  реальный стриминг, без прокси.
- Flowseal `tg-ws-proxy` — общий компонент, НЕ тронут (лог стабильный:
  1 active, cf=70 pool, err=0); tg-video к TG подключён.
- Journal: ошибок нет; media stream-метрики пишутся по-новому
  (`first_byte=…ms`).

## 7. Rollback (документирован, готов)

v13 — строгое надмножество v12, поэтому:
1. **Без потери данных**: развернуть код 3.12.0 (архив/`git checkout 17bb860`)
   поверх v13-схемы — новые колонки/таблицы будут игнорироваться;
   `git checkout 17bb860 && sudo systemctl restart tg-video.service`.
2. **Полный**: restore `tg-video-20261214-083314-pre3130.sqlite3`
   (остановка записи не требуется — WAL-safe copy) + код 3.12.0.
   Данные, созданные между бэкапом и откатом (новые посты/задачи),
   будут потеряны — только в экстренном случае.
