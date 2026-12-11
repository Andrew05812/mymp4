# Security Audit — 3.10.1

Дата: 2026-12-11 (production + local). Область: mymp4 (FastAPI + Mini App +
SQLite). Общий infra (Flowseal, Workers, Tailscale) — вне scope, только диагностика.

## 1. Auth (Mini App / API)

| Проверка | Результат |
|---|---|
| `GET /api/posts`, `/api/topics`, `/api/queue` без initData | **401** (production, 2026-12-11) |
| initData HMAC (WebAppData + bot token) owner-проверка | 200 на `/api/monitoring` |
| Парольный гейт / lockout / owner / revocation | `test_password_auth`, `test_374_auth`, `test_375_auth`, `test_375_allowlist` — в составе 387 passed |
| E2E 401-ветки (Topics CRUD без auth) | e2e_393 — в ALL PASS |

## 2. Секреты

| Проверка | Результат |
|---|---|
| Git: `.env`, session, *.db, WAL | **не отслеживаются** (только `.env.example`) |
| `.env`, `data/session.session` | mode **600**, владелец `adelf` |
| `data/data.db` | mode **600** (усилено в 3.10.1) |
| `healthz` / `/api/monitoring` payload | без токенов/ключей (secret-leak scan: CLEAN) |
| Diff 3.10.1 (277 строк) | secret scan — чист |
| Логирование | без секретов (journalctl-проверка при деплое) |

## 3. SQL / инъекции

- Все запросы — параметризованные (`?`-плаceholders).
- Единственные f-string SQL: `IN ({q})` где `q = ",".join("?" * len(ids))` —
  безопасный idiom (только число плацеhоулдеров, данные — параметры).
- User-вход в SQL не вставляется нигде (аудит `app/`).

## 4. API surface (новое в 3.10.1)

- `dest_topic` — `int | None`, gt=0; резолв server-side; 404 (нет) / 409
  (disabled) / 400 (топик без chat и без TARGET_CHAT) — покрыто тестами.
- `ForwardPostRequest.mode` — regex-ограничен (`^(original|custom)$`).
- Правила/Топики: `RulesIn`/`TopicIn` — nullable поля, `max_length` на
  шаблонах, ints на numeric; `caption_template` ≤ 2000.
- Manual forward — **audit-only** (более не создаёт очередь; устранён путь
  фантомных dead_letter).

## 5. XSS / клиент

- UI-escape `tgvEsc` на динамических вставках (наследие 3.9.0, без изменений
  в 3.10.1 кроме новых полей allow_text — ввод через checkbox/select, не raw HTML).
- Visual QA: **0 console errors** на 167 shots (10 viewport × light/dark + flows).

## 6. Файлы / media

- Media-эндпоинт: путь через `frame_dir`/storage, `test_file_security_374`
  (path traversal) — в 387 passed.
- Cache-заголовки: `test_cache_headers` — passed.

## Замечания (не дефекты mymp4)

- Worker A/B: CF-edge сбои (1010 / TLS-hang) — инфраструктурный уровень
  (GMKtec DevOps). Не влияет на auth-модель mymp4.
- `AUTH_MULTI_USER=1`, `AUTH_REQUIRED=1` — policy owner'а, без изменений.
