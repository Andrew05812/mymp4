# mymp4 3.8.0 — Comprehensive Product, Telegram, UX & Reliability Upgrade

Полный QA-цикл релиза 3.8.0: 8 направлений (docs reconciliation, реальный
Telegram, auth/безопасность, надёжность, UX/UI, производительность, полная
регрессия + безопасный деплой, документация).

**Ветка:** `feat/3.8.0-comprehensive-upgrade` (поверх `origin/main` = `a99c5cc`).
**Деплой:** GMKtec K12 (`mysw`, `tg-video.service`).

## 8 направлений → документы

| # | направление | документ | статус |
|---|---|---|---|
| 1 | Reconcile 3.7.6 docs с фактическим состоянием | commit `269c0ab` | ✅ |
| 2 | Реальный Telegram integration QA (beyond FakeClient) | [`telegram-integration.md`](./telegram-integration.md) | ✅ |
| 3 | Full auth/multi-user matrix + security audit | [`auth-security.md`](./auth-security.md) | ✅ |
| 4 | Reliability, backup, monitoring, recovery | [`reliability.md`](./reliability.md) | ✅ |
| 5 | UX/UI audit + improvements (9 ширин, реальн. браузер) | [`ux-audit.md`](./ux-audit.md), [`visual-qa.md`](./visual-qa.md) | ✅ |
| 6 | Performance + scaling (load datasets, p50/p95) | [`performance.md`](./performance.md), [`load-testing.md`](./load-testing.md) | ✅ |
| 7 | Full regression + safe production release | [`regression-report.md`](./regression-report.md), [`deployment-report.md`](./deployment-report.md) | ✅ |
| 8 | Документация (16 docs) + reproducible QA | (этот README + все) | ✅ |

## Все 16 документов

1. [`README.md`](./README.md) — этот индекс.
2. [`architecture-review.md`](./architecture-review.md) — архитектура + обоснование
   (почему SQLite, single-worker, 3-слойная auth, orphan-only storage).
3. [`telegram-integration.md`](./telegram-integration.md) — реальный Telegram QA.
4. [`auth-security.md`](./auth-security.md) — auth matrix + security audit.
5. [`reliability.md`](./reliability.md) — надёжность, бэкапы, мониторинг, recovery.
6. [`storage.md`](./storage.md) — orphan-only storage, restore-safety.
7. [`ux-audit.md`](./ux-audit.md) — UX/UI аудит (найден + исправлен дефект).
8. [`visual-qa.md`](./visual-qa.md) — визуальная QA (методика, метрики).
9. [`performance.md`](./performance.md) — производительность (N+1 fix, анализ).
10. [`load-testing.md`](./load-testing.md) — load-замеры (датасеты, p50/p95).
11. [`user-scenarios.md`](./user-scenarios.md) — проверенные сценарии.
12. [`regression-report.md`](./regression-report.md) — полная регрессия.
13. [`deployment-report.md`](./deployment-report.md) — деплой 3.8.0 на GMKtec.
14. [`known-limitations.md`](./known-limitations.md) — известные ограничения.
15. [`rollback.md`](./rollback.md) — план отката.
16. [`final-report.md`](./final-report.md) — финальный отчёт.

## Ключевые изменения 3.8.0 (кодовое)

| изменение | эффект | commit |
|---|---|---|
| **Worker-stall signal** (`stale_inflight` + `worker` in `/api/monitoring` + UI-баннер) | сигнал о зависшем воркере (не авто-возврат) | `184a76e` |
| **Versioned backup** (`deploy/backup_tg_video_db.py` + service/timer) | надёжный daily WAL-бэкап в репо | `184a76e` |
| **Overflow-меню ⋯** в карточке источника (аккаунт + копировать ID) | 5 основных контролов в одну строку от 320px (исправлен per-row wrap) | `e55e0f8` |
| **9-ширинная визуальная QA** (320…1440) + console-error check | 279 проверок / 0 сбоев | `e55e0f8` |
| **Batched post hydration** (N+1 → 2 запроса) | история постов: 101→2 запроса, меньше удержание RLock | `c296827` |
| **`__version__` 3.8.0** | честная версия | `eb4e9e3` |
| **XSS regression test** (frontend) | закрывает вектор (title/category экранируются) | `bc44817` |
| **fix no-ffmpeg PATH strip (Linux)** | тест «no ffmpeg» валиден и на Windows, и на Linux | `06dc8fc` |

## Итоговые метрики

- **Регрессия:** pytest 319/319 (Windows + Linux/Ubuntu 24.04), ruff `app/` clean,
  frontend 37/37, визуальная QA 279/0, реальный Telegram 107 доставок/0 orphan,
  linux_compat 12/12.
- **5 реальных наблюдений → исправлений** (все с регрессионными тестами).
- **Данные/схема:** без изменений схемы (v9), данные не тронуты, орфаны-медиа не
  удаляются.

## Воспроизведение QA (кратко)

```bash
cd /c/Users/Andre/projects/mymp4
# pytest (Windows + Linux)
.venv/Scripts/python.exe -m pytest -q -p no:warnings
# ruff
.venv/Scripts/python.exe -m ruff check app/
# frontend
node --test tests/frontend/ui-logic.test.js tests/ui-ops.test.mjs
# визуальная QA (нужна фикстура)
.venv/Scripts/python.exe tests/e2e/fixture_app.py --port 8200 --workdir .qa380 &
.venv/Scripts/python.exe tests/e2e/visual_qa.py --base http://127.0.0.1:8200 --out qa-artifacts/380
# производительность
.venv/Scripts/python.exe tests/e2e/perf_benchmark.py
.venv/Scripts/python.exe tests/e2e/perf_endpoints.py
# Linux/Ubuntu 24.04 (Docker)
MSYS_NO_PATHCONV=1 docker run --rm -v "C:/Users/Andre/projects/mymp4:/app" mp4linux-base:latest \
  bash -c "cd /app && /opt/venv/bin/python -m pip install -q pytest httpx anyio && /opt/venv/bin/python -m pytest -q -p no:warnings"
```
