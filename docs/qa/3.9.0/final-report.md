# mymp4 3.9.0 — Final Report

## Цель задачи (кратко)

Провести **полный product-completion pass** (FR-01…FR-11) — реализовать,
проверить и задокументировать; закрыть локальный QA, кросс-ОС регрессию,
визуальную QA, деплой в прода, верификацию в проде; подготовить **22 документа**
в `docs/qa/3.9.0/`.

## Итог (статус 3.9.0)

- **Версия 3.9.0** — `__version__` + деплой-метка 3.9.0. **Схема v9 (без изменения).**
- **Деплой в прода выполнен (2 стадии):** полный 3.9.0 (`b05658a` → `dfc734c`)
  и конкурентный фикс (`dfc734c` → `0c0eb44`). HEAD прода = **`0c0eb44`**.
- **Производительность/надёжность:** 3 дефекта найдены и исправлены (каждый с
  регрессионным тестом).
- **22 документа** — написаны (этих), в `docs/qa/3.9.0/`.
- **1 открытый пункт** — публичный Cloudflare Worker B (таймаут; app/Funnel ок).

## 1. Реализовано (по FR)

| FR | что | статус |
|---|---|---|
| 01 | Навигация + честные ссылки (source→post→оригинал; т.ч. `t.me/<user>/<msg>` / честный fallback) | **VERIFIED** (e2e_392 15/15) |
| 02 | Очередь delete/retry/cancel/verify-retry + 3-стороннее различение | **VERIFIED-LOCAL** (e2e_391) |
| 03 | Альбомы (1 пост, items по message_id; кадр только single video) | **VERIFIED-PROD-DATA** (31 альбом) |
| 04 | Регенерация кадра (single videos) | **VERIFIED-LOCAL** (endpoint + FFmpeg; real-TG «другой кадр» не прогонялся) |
| 05 | Подписи: один рендерер, preview == applied (keep/replace/prepend/append/remove) | **VERIFIED-LOCAL** |
| 06 | Полный превью поста | **VERIFIED-LOCAL** |
| 07 | Per-post действия (caption/delete/regen/forward) | **VERIFIED-LOCAL** |
| 08 | Топика/типы + совместимость | **PARTIAL** (`/api/topics` нет — честно; типы/правила закрыты) |
| 09 | Глобальный «Предыдущие посты» + count == filter | **VERIFIED-LOCAL** (e2e_390 12/12) |
| 10 | Auth: open-access + общий пароль + 7-day grant + lockout 5×10 + owner + revocation + §5 launcher | **VERIFIED-LOCAL** (real-TG §5-поток не прогонялся) |
| 11 | Multi-account: dedup-каталог, app-user ≠ reading-account, история сохраняется, is_primary | **VERIFIED-PROD-DATA** (is_primary в проде; real-TG импорт не прогонялся) |

**Границы соблюдены:** **нет** второго авто-публикующего бота (mymp4 =
единственный self-contained bot/parser); FR-10 §5 — опциональный launcher.
**Не трогалась** общая инфраструктура (Flowseal/Worker A/B/Tailscale/mybot/lnd).

## 2. Дефекты (найдены + исправлены, каждый с тестом)

1. **FR-11 `is_primary`** (`0890813`) — основной (id=1) не помечался →
   `_ensure_primary()` авторитетен, идемпотентно чинит старые БД. Прода: ровно
   один primary (id=1, @ad4mp4).
2. **FR-10 `state_of()`** (`aa24c33`) — инвертированный приоритет восстановлен
   (owner > revoked > blocked > allowed).
3. **§8 конкурентные 500** (`0c0eb44`) — одна общая conn → **`ThreadLocalConnection`**
   (per-thread). 300 конкурентных `GET /api/accounts`: было много 500 → **0/300**.

## 3. Проверки (метрики)

- **Регрессия:** pytest **345 passed + 1 skipped** (Windows), **346 passed**
  (Linux/Ubuntu 24.04); ruff `app/` clean; frontend **19/19**; linux_compat **12/12**.
- **In-process E2E:** `e2e_390` **12/12**, `e2e_391` **23/23**, `e2e_392` **15/15**.
- **Визуальная QA:** **351 / 0 / 149** (9×2×8).
- **Данные:** schema v9 без изменения; prod: 31 альбом, 116 постов / 6 источников,
  1 аккаунт (is_primary=1), queue ~657 (моментально).
- **Бэкапы:** daily 03:15, online SQLite backup API, **новый pre-deploy бэкап
  восстановим** (integrity ok, schema 9, таблицы на месте).

## 4. GitHub

- **Branch:** `feat/3.9.0-user-requirements` (head `a85d53f`) → **merge в `main`**
  (merge-commit `dfc734c`); конкурентный фикс `0c0eb44` — непосредственно в `main`.
- **HEAD `main`:** **`0c0eb44`** (`origin/main` = `0c0eb44`, опубликовано).
- **Коммиты 3.9.0 (2095d02 → 0c0eb44):**
  `b7b840e`, `d1d6c9f`, `002e97f`, `ed1a7b3`, `aa24c33`, `0890813`, `ccbc426`,
  `a85d53f`, `dfc734c` (merge), `0c0eb44`.
- **22 документа + 29 скриншотов** — **написаны/сохранены, но НЕ закоммичены**
  (по ТЗ); коммит делает родительский промпт.
- **Секреты:** в новых файлах/логах/diff **нет** (`.env`/`session.session` не
  выгружались).

## 5. Прода

- **HEAD:** `0c0eb44`; `__version__` 3.9.0; **`tg-video.service` active**
  (NRestarts=0); **`healthz` 200**, `telegram_connected: true`,
  user_id `9014542875`; схема **v9**.
- **Два деплоя** (с pre-deploy бэкапами): `b05658a` → `dfc734c` → `0c0eb44`.

## 6. Открытые проблемы / ограничения (честно)

1. **Публичный Cloudflare Worker B** — таймаут (0 bytes) на момент деплоя;
   app (`127.0.0.1:8080`) и Funnel (`mysw.taildbba3c.ts.net`) **VERIFIED**
   (200, быстрый). Вероятно транзиент Cloudflare. Worker-редеплой — через
   Cloudflare API (в сессии недоступен). **Funnel-фолбэк работает.**
   BLOCKED/monitoring.
2. **Интерактивные real-TG UI-потоки** (реальная доставка альбома FR-03,
   multi-account FR-11, §5 launcher FR-10, «другой кадр» FR-04) — **не
   прогонялись в сессии** (нужна сессия владельца / второй аккаунт). Закрыто
   кодом + локальными E2E + живыми данными прода.
3. **FR-08 «топики как объект»** — PARTIAL (`/api/topics` нет).

## Заключение

3.9.0 — **product-completion pass**: FR-01…FR-11 закрыты (с честными статусами,
в т.ч. 1 PARTIAL и 4 real-TG-подпункта, помеченных как не прогонявшиеся в сессии),
3 дефекта исправлены с тестами, полная регрессия зелёная на двух ОС, деплой в
прод выполнен с подтверждением восстановления. Единоличный открытый пункт —
публичный Worker B (app/Funnel работают).
