# mymp4 3.9.0 — Final Closeout (честный итог, 2026-12-09)

Этот документ — **окончательная точка** 3.9.0. Он фиксирует **реальные** статусы
(без завышения), что проверено живыми данными / локально / не проверялось,
решение по публичному Worker B и что остаётся на 3.10.0.

Ключевые принципы честности:
- `VERIFIED` — только если прогонено реальным прогоном / живыми данными.
- `VERIFIED-LOCAL` — код + локальные unit/E2E (in-process, FakeClient), **без** real-TG.
- `VERIFIED-PROD-DATA` — сверено с **живой** БД прода (read-only).
- `BLOCKED` — не выполнялось из-за отсутствия тестового аккаунта/канала/сессии.
- Локальный E2E **не является** real-TG приёмкой.

## 1. Статусы FR (окончательные)

| FR | область | статус | основание |
|---|---|---|---|
| 01 | Навигация / честные ссылки | **VERIFIED-LOCAL** | `e2e_392` 15/15 (in-process); real-TG навигация **не** гонялась |
| 02 | Очередь delete/retry/cancel/verify-retry | **VERIFIED-LOCAL** | `e2e_391` 23/23 (in-process) |
| 03 | Альбомы (1 пост, items по message_id) | **VERIFIED-PROD-DATA** | 31 реальный альбом в живой БД прода (read-only); реальная **доставка** нового альбома **BLOCKED** |
| 04 | Регенерация кадра | **VERIFIED-LOCAL** | endpoint + FFmpeg (linux_compat 12/12); real-TG «другой кадр» **BLOCKED** |
| 05 | Подписи (один рендерер, preview==applied) | **VERIFIED-LOCAL** | `e2e_391` (in-process) |
| 06 | Полный превью поста | **VERIFIED-LOCAL** | `e2e_391`/`e2e_392` (in-process) |
| 07 | Per-post действия | **VERIFIED-LOCAL** | `e2e_391` (in-process) |
| 08 | Топика / типы контента + совместимость | **PARTIAL** | типы/правила через `/api/rules/*`; **`/api/topics` нет** → полная реализация в **3.10.0** |
| 09 | Глобальный «Предыдущие посты» + count==filter | **VERIFIED-LOCAL** | `e2e_390` 12/12 (in-process) |
| 10 | Auth open-access + grant + lockout + owner + revocation + §5 launcher | **VERIFIED-LOCAL** | unit + `e2e_391`; real-TG §5-поток **BLOCKED** (нет бота/аккаунта) |
| 11 | Multi-account (dedup, app-user≠reading, история, is_primary) | **VERIFIED-LOCAL**; `is_primary` отдельно **VERIFIED-PROD-DATA** | код + unit + `e2e_391`; `is_primary=1` сверено с живой БД; real-TG multi-account импорт **BLOCKED** |

**Итого:** 0 FR с безосновательным `VERIFIED`. 8 — `VERIFIED-LOCAL`, 2
(`is_primary` в FR-11, FR-03 по данным) — `VERIFIED-PROD-DATA`, 1 — `PARTIAL`.
Real-TG интерактивные потоки — **BLOCKED** (см. §4).

## 2. 3 дефекта 3.9.0 (найдены + исправлены, каждый с регрессионным тестом)

1. **FR-11 `is_primary`** (`0890813`) — id=1 не помечался `is_primary=1`;
   `_ensure_primary()` теперь авторитетен + идемпотентен. Прода: ровно один primary.
2. **FR-10 `state_of()`** (`aa24c33`) — инвертированный приоритет восстановлен
   (owner > revoked > blocked > allowed).
3. **§8 конкурентные 500** (`0c0eb44`) — одна общая sqlite3-соединение → **500 под
   нагрузкой** (`NoneType` на COUNT, `InterfaceError`); исправлено
   **`ThreadLocalConnection`** (per-thread соединения к одному WAL-файлу).
   300 конкурентных `GET /api/accounts`: было много 500 → **0/300**.

## 3. Метрики (проверено)

- **Регрессия:** pytest **345 passed + 1 skipped** (Windows; POSIX SIGTERM-skip),
  **346 passed** (Linux/Ubuntu 24.04 — SIGTERM-тест проходит); ruff `app/` clean;
  frontend **19/19**; `deploy/qa/linux_compat.sh` **12/12**.
- **In-process E2E:** `e2e_390` 12/12, `e2e_391` 23/23, `e2e_392` 15/15.
- **Визуальная QA:** **351 checks / 0 failed / 149 shots** (9 ширин × 2 темы × 8 вкладок;
  в репо 29 скриншотов).
- **Данные:** schema v9 **без изменения**; данные не тронуты.

## 4. Real-TG приёмка (честно)

**Не прогонялись** (нет тестового TG-аккаунта / безопасного тестового канала /
сессии владельца — **BLOCKED**, не фейк):
- реальная **доставка** нового альбома (FR-03) на реальный TG;
- real-TG **multi-account** импорт (FR-11);
- **§5 launcher** в реальном TG (FR-10);
- real-TG **«другой кадр»** (FR-04).

Закрыто на уровне: кода + локальных unit/E2E + **живых данных прода** (FR-03/FR-11
по read-only-данным) + подтверждённого подключения (`telegram_connected: true`,
owner user_id `9014542875`). Подробно — `real-telegram-acceptance.md` (заполняется
отдельно) и `telegram-integration.md`.

## 5. Публичный Mini App / Worker B (решено)

- **Worker B развёрнут и функционален** (проверено 2026-12-09 от `mysw` через
  `curl --resolve` на known-good CF edge IP: `172.64.80.1`, `162.159.140.98`,
  `8.6.112.5`): `/` → 200 79375 B `<title>mymp4</title>`; `/healthz` → 200;
  `/static/ui-posts.js` → 200 48597 B; `/api/state`+`/api/posts` (без initData) →
  **401** `{"detail":"missing init data"}` (защищённый API достижим, не 500/таймаут).
- **Причина** таймаутов на момент деплоя (0 bytes) — **транзиент Cloudflare Edge**
  (master-doc §4: часть CF Edge-IP принимает TCP, но виснет на TLS-handshake ~15 с;
  default-resolved IP на тот момент — IPv6 `2a06:98c1:…` / `188.114.96.x`).
  Это **не сбой Worker и не дефект mymp4**; mymp4 не управляет edge-роутингом клиента.
- **Funnel-фолбэк** `https://mysw.taildbba3c.ts.net/` работает всегда (200, быстрый).

## 6. Git / деплой (факт на 2026-12-09)

- **`origin/main` = `4269fb8`** (docs-only: 22 файла + 29 скриншотов).
- **Код в проде = `0c0eb44`** (конкурентный фикс); git на сервере синхронизирован
  до `4269fb8`.
- Цепочка 3.9.0: `b7b840e` → `d1d6c9f` → `002e97f` → `ed1a7b3` → `aa24c33` →
  `0890813` → `ccbc426` → `a85d53f` → `dfc734c` (merge) → `0c0eb44` → `4269fb8` (docs).
- **Прода:** `tg-video.service` active (NRestarts=0), `healthz` 200,
  `telegram_connected: true`, `__version__` 3.9.0, schema v9.
- **Откат:** 3.8.0 = `87b62a0`; 3.9.0 = `git checkout 0c0eb44` (v9-совместим) + restart.

## 7. Честно незакрыто (переходит в 3.10.0 / требует ресурсов)

1. **FR-08 «топики как объект»** — PARTIAL → полная реализация **Topics** в 3.10.0
   (CRUD `/api/topics`, политики типов контента, фильтры/роутинг, превью по логике отправки).
2. **Real-TG приёмка** (FR-03 доставка, FR-11 импорт, FR-10 §5, FR-04 кадр) —
   требует тестового TG-аккаунта/канала или сессии владельца (**BLOCKED**).
3. **Публичный URL** доступен при «хорошем» CF edge; транзиентные таймауты при
   «плохом» edge — сторона Cloudflare (мониторинг, не дефект mymp4).
