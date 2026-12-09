# mymp4 3.9.0 — Product-Completion Pass (FR-01…FR-11)

Полный QA-цикл релиза **3.9.0**: замыкание функциональных требований
FR-01…FR-11, найденные и исправленные дефекты, полная регрессия на двух ОС,
реальная верификация по живым данным прода, безопасный деплой на GMKtec K12 и
25 документов.

**Код в проде:** `0c0eb44` (ветка `feat/3.9.0-user-requirements` → merge в `main`).
**Схема БД:** v9 (без изменения — у 3.9.0 нет миграции).
**Сервер:** `mysw` (GMKtec K12), `tg-video.service`, `telegram_connected: true`,
реальный owner user_id `9014542875`, NRestarts=0.

## Что даёт 3.9.0 (по FR)

| FR | требование | статус | документ |
|---|---|---|---|
| 01 | навигация / честные гиперссылки (source→post→оригинал в TG) | **VERIFIED-LOCAL** (e2e `e2e_392`, 15/15 — локальный in-process; real-TG навигация не гонялась) | [`navigation-and-posts.md`](./navigation-and-posts.md) |
| 02 | очередь: delete/retry/cancel/verify-retry + 3-стороннее различение | **VERIFIED-LOCAL** (e2e `e2e_391`) | [`queue-and-history.md`](./queue-and-history.md) |
| 03 | альбомы (один пост, items по message_id) | **VERIFIED-PROD-DATA** (31 реальный альбом) | [`albums-and-media.md`](./albums-and-media.md) |
| 04 | регенерация кадра (single videos) | **VERIFIED-LOCAL** (endpoint + FFmpeg via linux_compat) | [`albums-and-media.md`](./albums-and-media.md) |
| 05 | подписи: один рендерер, preview == applied | **VERIFIED-LOCAL** | [`captions-and-preview.md`](./captions-and-preview.md) |
| 06 | полный превью поста | **VERIFIED-LOCAL** | [`captions-and-preview.md`](./captions-and-preview.md) |
| 07 | per-post действия (caption/delete/regen/forward) | **VERIFIED-LOCAL** | [`captions-and-preview.md`](./captions-and-preview.md) |
| 08 | топика / типы контента + совместимость | **PARTIAL** (правила через `/api/rules/*`; `/api/topics` нет — честно) | [`topics-and-content-types.md`](./topics-and-content-types.md) |
| 09 | глобальный раздел «Предыдущие посты» + count==filter | **VERIFIED-LOCAL** (e2e `e2e_390`, 12/12) | [`navigation-and-posts.md`](./navigation-and-posts.md) |
| 10 | auth: open-access + общий пароль + §5 launcher bot | **VERIFIED-LOCAL** (unit; real-TG §5-поток не гонялся) | [`telegram-authentication.md`](./telegram-authentication.md) |
| 11 | multi-account: dedup-каталог, is_primary, история сохраняется | **VERIFIED-LOCAL** (is_primary отдельно: `VERIFIED-PROD-DATA` — сверено с живой БД; real-TG multi-account импорт не гонялся) | [`multi-account-architecture.md`](./multi-account-architecture.md) |

Статусы честные: `VERIFIED` = проверено реальным прогоном/живыми данными;
`VERIFIED-LOCAL` = код + локальные unit/E2E (без real-TG); `VERIFIED-PROD-DATA` =
сверено с живой БД прода (read-only); `PARTIAL` = закрыто частично.

## 3 дефекта (найдены + исправлены, каждый с регрессионным тестом)

1. **FR-11 `is_primary`** — основной аккаунт (id=1) никогда не помечался
   `is_primary=1` (UI не мог показать «основной» / скрыть delete). `_ensure_primary()`
   теперь авторитетен (id=1→1, остальные→0), идемпотентно чинит старые БД.
   `0890813`. Проверено в проде (ровно один primary).
2. **FR-10 `state_of()`** — регрессия 3.9.0 инвертировала приоритет; восстановлен
   owner > revoked > blocked > allowed. `aa24c33`.
3. **§8 DB-конкурентность** — одна общая sqlite3-соединение (`check_same_thread=False`)
   без сериализации → 500 под нагрузкой (`NoneType` на COUNT, `InterfaceError`).
   Исправлено **per-thread соединениями** (`ThreadLocalConnection`). `0c0eb44`.
   300 конкурентных `GET /api/accounts`: было много 500 → стало **0/300**.

## Итоговые метрики

- **Регрессия:** pytest **345 passed + 1 skipped** (Windows; POSIX SIGTERM-skip),
  **346 passed** (Linux/Ubuntu 24.04 — SIGTERM-тест проходит); ruff `app/` clean;
  frontend **19/19**; linux_compat **12/12**.
- **In-process E2E:** `e2e_390` **12/12**, `e2e_391` **23/23**, `e2e_392` **15/15**.
- **Визуальная QA:** **351 checks / 0 failed / 149 shots** (9 ширин × 2 темы × 8 вкладок).
- **Данные:** схема v9 без изменения, данные не тронуты. Прода: 31 альбом,
  116 постов / 6 источников, 1 аккаунт (is_primary=1), queue ~657 (моментально).

## Публичный Mini App — Worker B (диагностика завершена 2026-12-09)

**Результат: Worker Б РАЗВЁРНУТ И ФУНКЦИОНАЛЕН.** Таймауты на момент деплоя
не были сбоем Worker — это **известный транзиент Cloudflare Edge** (master-doc §4:
часть CF Edge-IP принимает TCP, но зависает на TLS-handshake ~15 с).

Проверено от `mysw` (валидная внешняя точка) через `curl --resolve` на
**known-good CF Edge IP** (master-doc §4): `172.64.80.1`, `162.159.140.98`, `8.6.112.5`:
- `/` → **200**, 79375 B, `<title>mymp4</title>`;
- `/healthz` → **200**; `/static/ui-posts.js` → **200**, 48597 B;
- `/api/state`, `/api/posts` (без initData) → **401** `{"detail":"missing init data"}`
  (защищённый API достижим и отвечает — НЕ 500/таймаут).

Причина таймаутов: Worker B резолвится на CF Edge IP, на которых TLS-handshake
зависает (по умолчанию на момент проверки — IPv6 `2a06:98c1:…` / `188.114.96.x`).
Это **маршрутизация Cloudflare Edge, а не дефект mymp4 и не сбой Worker**; mymp4
не управляет тем, какой CF Edge получает клиент. Прямой Funnel
`https://mysw.taildbba3c.ts.net/` работает всегда (фолбэк).

Статус: Worker B **UP + функционален** (HTML + assets + защищённый API проверены
через known-good edge). Публичный URL доступен, когда клиент роутится на «хороший»
edge; при попадании на «плохой» edge — транзиентный таймаут (сторона Cloudflare).
См. [`deployment-report.md`](./deployment-report.md), [`known-limitations.md`](./known-limitations.md).

## Все документы (25)

1. [`README.md`](./README.md) — этот индекс.
2. [`requirements-traceability.md`](./requirements-traceability.md) — FR-01…11 → код/тест/статус.
3. [`architecture-review.md`](./architecture-review.md) — архитектура изменений.
4. [`navigation-and-posts.md`](./navigation-and-posts.md) — FR-01 + FR-09.
5. [`albums-and-media.md`](./albums-and-media.md) — FR-03 + FR-04.
6. [`captions-and-preview.md`](./captions-and-preview.md) — FR-05 + FR-06 + FR-07.
7. [`queue-and-history.md`](./queue-and-history.md) — FR-02.
8. [`topics-and-content-types.md`](./topics-and-content-types.md) — FR-08.
9. [`telegram-authentication.md`](./telegram-authentication.md) — FR-10.
10. [`multi-account-architecture.md`](./multi-account-architecture.md) — FR-11.
11. [`telegram-integration.md`](./telegram-integration.md) — Telethon + Flowseal, real-TG.
12. [`security.md`](./security.md) — auth-цепочка + аудит.
13. [`reliability-and-backups.md`](./reliability-and-backups.md) — бэкапы, worker-stall.
14. [`performance-and-concurrency.md`](./performance-and-concurrency.md) — N-parallel, fix 500.
15. [`ux-audit.md`](./ux-audit.md) — аудит ежедневных потоков.
16. [`visual-qa.md`](./visual-qa.md) — 9×2×8 harness, 351/0/149.
17. [`user-scenarios.md`](./user-scenarios.md) — end-to-end сценарии.
18. [`regression-report.md`](./regression-report.md) — полная регрессия.
19. [`deployment-report.md`](./deployment-report.md) — два деплоя + открытый Worker.
20. [`known-limitations.md`](./known-limitations.md) — ограничения.
21. [`rollback.md`](./rollback.md) — план отката.
22. [`final-report.md`](./final-report.md) — итоговый отчёт.
23. [`FINAL-CLOSEOUT.md`](./FINAL-CLOSEOUT.md) — **честный итог** (окончательные статусы FR, Worker B, real-TG).
24. [`real-telegram-acceptance.md`](./real-telegram-acceptance.md) — real-TG приёмка (честно: PASS/BLOCKED).
25. [`post-release-functional-audit.md`](./post-release-functional-audit.md) — post-release UX/functional аудит.

## Коммиты 3.9.0 (2095d02 → 0c0eb44)

```
b7b840e feat(3.9.0) FR-10: open access -- any Telegram id authenticates via shared password
d1d6c9f feat(3.9.0/FR-09): global 'Previous Posts' section + count-matches-filter fix
002e97f test(3.9.0/FR-10): explicitly assert is_access_granted is False after revocation
ed1a7b3 feat(3.9.0/FR-10 §5): embedded Mini App launcher bot (opt-in, self-contained)
aa24c33 fix(3.9.0): restore state_of priority + align legacy allowlist tests
0890813 fix(3.9.0/FR-11): flag the primary account + add FR E2E verification suite
ccbc426 test(3.9.0/§8): real N-parallel worker test + worker-stall detection
a85d53f test(3.9.0/FR-01): navigation + honest-Telegram-link audit (E2E)
dfc734c merge: mymp4 3.9.0 (FR-01..FR-11 completion pass)
0c0eb44 fix(3.9.0/§8): per-thread DB connections -- eliminates the concurrency 500s
```

## Воспроизведение QA (кратко)

```bash
cd /c/Users/Andre/projects/mymp4
# pytest (Windows)
.venv/Scripts/python.exe -m pytest -q -p no:warnings
# ruff
.venv/Scripts/python.exe -m ruff check app/
# frontend
node --test tests/frontend/
# in-process E2E
.venv/Scripts/python.exe tests/e2e/e2e_390_global_posts.py
.venv/Scripts/python.exe tests/e2e/e2e_391_fr_verification.py
.venv/Scripts/python.exe tests/e2e/e2e_392_navigation.py
# визуальная QA (нужна фикстура)
.venv/Scripts/python.exe tests/e2e/fixture_app.py --port 8200 --workdir .qa390 &
.venv/Scripts/python.exe tests/e2e/visual_qa.py --base http://127.0.0.1:8200 --out qa-artifacts/390
# Linux/Ubuntu 24.04 (Docker)
MSYS_NO_PATHCONV=1 docker run --rm -v "C:/Users/Andre/projects/mymp4:/app" mp4linux-base:latest \
  bash -c "cd /app && /opt/venv/bin/python -m pip install -q pytest httpx anyio && /opt/venv/bin/python -m pytest -q -p no:warnings"
```
