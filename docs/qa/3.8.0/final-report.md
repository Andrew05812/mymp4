# mymp4 3.8.0 — Final Report

Комплексный QA-релиз завершён: 8 направлений, 5 реальных дефектов найдено и
исправлено, полная регрессия на двух ОС, безопасный деплой на GMKtec K12, 16
документов.

## Что сделано (8 направлений)

| # | направление | результат |
|---|---|---|
| 1 | Reconcile 3.7.6 docs | commit `269c0ab` — 3.7.6-доки сверены с фактом |
| 2 | Реальный Telegram QA | commit `5c01e95` — 107 реальных доставок, 18 альбомов, 0 orphan (beyond FakeClient) |
| 3 | Auth/безопасность | commit `bc44817` — 3-слойная модель подтверждена, 0 P0/P1, +XSS regression test |
| 4 | Reliability | commit `184a76e` — worker-stall signal + versioned backup (daily WAL) |
| 5 | UX/UI | commit `e55e0f8` — **найдён + исправлен** per-row wrap; overflow-меню ⋯; 9-ширинная QA |
| 6 | Performance | commit `c296827` — **найден + исправлен** N+1 (101→2 запроса); load-бенчмарки |
| 7 | Regression + deploy | `regression-report` + `deployment-report` — всё зелёное, деплой успешен |
| 8 | Документация | 16 документов в `docs/qa/3.8.0/` + воспроизводимая QA-база |

## Найденные и исправленные дефекты (5, все с регрессионными тестами)

1. **UX: действия карточки переносились на 2-ю строку (≤375px)** — «Посты»
   осиревала. → overflow-меню ⋯ (аккаунт + копировать ID) + компактная строка.
2. **Perf: N+1 в истории постов** (101 запрос на страницу 100). → batched hydration
   (2 запроса).
3. **Reliability: нет сигнала о зависшем воркере.** → `stale_inflight()` + `worker`
   в `/api/monitoring` + UI-баннер.
4. **`__version__` = 2.0.0** (устарело). → 3.8.0.
5. **Test: «no ffmpeg» невалиден на Linux** (PATH-strip не скрывал `/usr/bin`). →
   исправлен helper (валиден и на Windows, и на Linux).

## Метрики (итог)

- **Регрессия:** pytest **319/319** (Windows) + **319 (Linux/Ubuntu 24.04, EXIT=0)**;
  ruff `app/` clean; frontend **37/37**; визуальная QA **279/0**; linux_compat **12/12**;
  реальный Telegram **107 доставок / 0 orphan**.
- **Производительность:** все key-эндпоинты **< 28 ms p99** (умеренный датасет
  500 постов / 3000 queue); N+1 устранён (101→2 запроса).
- **Деплой:** GMKtec K12, код `c96d514`, версия **3.8.0**, Telegram подключён
  (реальный user_id 9014542875), данные нетронуты, схема v9, публичный Mini App
  работает, soak стабилен.

## GitHub

- **PR #1**: https://github.com/Andrew05812/mymp4/pull/1 — **сделан в `main`**.
- `origin/main` = `c96d514` (merge commit). 8 коммитов ветки + 2 предшествующих
  3.7.6-doc + merge.
- Ветка `feat/3.8.0-comprehensive-upgrade` сохраняется (не удалена).

## Сервер (GMKtec K12)

- `tg-video.service`: **active, PID 2684517, NRestarts 0**.
- git HEAD `c96d514`, `app.__version__ = 3.8.0`.
- `telegram_connected: true`, `schema_version = 9`, `integrity_check = ok`.
- Публичный Mini App: HTTP 200, `<title>mymp4</title>`, статики 200.
- Pre-deploy backup: `/home/adelf/backups/tg-video-3.8.0-pre-20261209-004942`
  (WAL-safe, integrity ok). Rollback: `checkout 87b62a0` (3.7.6, v9-совместим).

## Что НЕ менялось (сохранено)

- Аутентификация (3 слоя, owner-всегда, allow-list) — без изменений.
- SQLite (single-conn + RLock + WAL) — без смены движка.
- Storage (orphan-only, restore-safety keep=5) — перепроверен.
- `.env`, `session.session`, данные, Flowseal/Worker A/B/Tailscale/mybot — не
  трогались.

## Оставшиеся (неблокирующие) — см. known-limitations.md

- `/api/posts` count не учитывает текстовый `q` (UX-нюанс, отдельный фикс).
- backup service/timer 3.8.0 развёрнуты на диск, но **не enable'нуты** (отдельное
  согласованное действие, чтобы не менять поведение).
- Конкурентность (N-параллельных) не моделируется нагрузочным прогоном (sequential).

## Вывод

**3.8.0 успешно выпущен и развёрнут.** Все 8 направлений закрыты, 5 реальных
дефектов исправлены (с тестами), регрессия зелёная на двух ОС, деплой безопасный
+ проверенный. Продукт стабильнее (worker-stall signal), быстрее (N+1), удобнее
(overflow-меню, 9-ширинный UI) и надёжнее документирован (16 docs).
