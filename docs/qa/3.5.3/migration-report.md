# 3.5.3 — Этапы переноса QA на Windows

Хронология (2026-12-03, всё время сессии ~09:30–10:30 UTC).

## Этап 1 — Разведка сред (до изменений)

1. Определено фактическое место исполнения каждого инструмента:
   bash/powershell → Windows AdeLF; Docker → Docker Engine Windows (WSL2);
   GMKtec DevOps MCP → mysw (stdio over SSH, Tailscale 100.116.158.118:2222).
2. Диагностика Windows: PowerShell 7.6.5, Python 3.12.4, Git 2.54, Node 26.13,
   Docker Desktop 29.8.1 (engine отвечает, linux-контейнеры, ~7.4 ГБ RAM),
   виртуализация включена, C: ~7 ГБ свободно. **Проблема виртуализации
   Docker Desktop, бывшая раньше, не воспроизведена** — Docker работает.
3. Read-only срез GMKtec: tg-video active (7887d9c, healthz ok,
   telegram_connected=true), mybot Up (4a1ff72), QA-нагрузка: 2 контейнера
   + Xvfb/noVNC.
4. GitHub: HEAD mymp4=7887d9c, mysw_bot=4a1ff72 — совпадают с ориентирами.

## Этап 2 — Локальные репозитории

1. Клонируемы оба репозитория в `C:\Users\Andre\projects` (полная история,
   без force; первый clone mymp4 прервался сетью — повтор прошёл).
2. Проверены: branch=main, HEAD=удалённый, чистые деревья.

## Этап 3 — Изучение QA-инфраструктуры

1. `deploy/qa` (compose, Dockerfile.app/qa, entry-browser.sh, раннеры) —
   описана; зависимости от GMKtec классифицированы: `network_mode: host`,
   `/work`, `/artifacts`, `/tmp/qa352`, `sys.path /work/tests/e2e`,
   `QA_OUT=/artifacts/…` — всё, что привязано к серверу, локализовано.
2. `fixture_app.py` — реальное приложение + реальная БД-фикстура +
   фиктивный токен: ключевой компонент, запускаемый нативно без Docker.
3. `telegram_mock.py` — WebApp-эмулятор с темами и всеми viewport.

## Этап 4 — Нативное окружение Windows

1. venv mymp4: requirements-dev + playwright; Chromium 159 установлен
   локально (~124 МБ).
2. venv mysw_bot: requirements + tests-requirements (по пакетам — стабильно).
3. pytest mymp4: **142 passed** (нативно, без Docker).
4. pytest mysw_bot: **78 passed** (нативно — штатный набор, который раньше
   исполнялся только в контейнере test.sh).

## Этап 5 — Браузерный QA на Windows

1. Запущена фикстура на `127.0.0.1:8091` (workdir в `.qa-runtime/`).
2. `probe_env.py` (headed): **hostname=AdeLF, Windows-11, Chromium
   ms-playwright** — место выполнения браузера зафиксировано; скриншот
   проверен визуально (UI корректен).
3. Прогон визуальной матрицы: 219/219 (89 скриншотов, 7 viewport × 2 темы).
4. UX: 49/49.
5. User session: 25/25 (video/trace/скриншоты, 0 console errors).
6. Edge: 21/21 — при записи отчёта выявлен переносимостный дефект
   (запись JSON без `encoding="utf-8"` роняла сессию на Windows/cp1251).
7. Исправлены все 10 мест записи отчётов + пути `/work` в 5 e2e-скриптах
   (минимальный патч, синтаксис и ruff-чистота новых файлов проверены).
8. Перепрогон всей e2e через `scripts/qa.py` (reset + e2e): c1c2 21/21,
   c3c4 20/20, user 25/25, edge 21/21 — exit 0.
9. manual_session (WebApp-эмулятор, явный initData, light+dark): passed.

## Этап 6 — B5: воспроизводимая регрессия

1. В mysw_bot добавлен `tests/unit/test_b5_queue_pause.py` (5 тестов):
   реальная SQL-команда бота `tgv_queue_set_paused` исполняется на
   scratch-БД production-схемы (monkeypatch `TGV_DB` и `host_run_json`),
   включая честный false-путь. **5 passed.**
2. Полный прогон mysw_bot: 83 passed (78 штатных + 5 новых).

## Этап 7 — Инструменты управления QA

1. `scripts/qa.py` (кроссплатформенный, stdlib): up/down/status/reset/
   test/e2e/visual/report; venv-бутстрап, pid-файл, healthz-ожидание,
   корректные exit codes; без секретов.
2. `scripts/qa.ps1` — тонкая Windows-обёртка.
3. `.gitignore`: bulk-артефакты 3.5.3 и `.qa-runtime/` не коммитятся
   (конвенция репозитория: курируемое — в `curated/`).
4. `tests/e2e/probe_env.py` — доказательство места выполнения браузера.

## Этап 8 — Снижение нагрузки GMKtec

1. Доказана независимость QA от production (поинты в
   server-load-reduction.md).
2. Остановлен compose-проект `qa` (без `-v`), QA-процессы хоста завершились,
   порты 6080/5900 закрыты. Образы, конфиг, данные — сохранены.
3. Production перепроверен: tg-video active + healthz + mybot Up.
4. Публичный Mini App: 200 OK (наблюдение: холодный ответ корневой страницы
   ~22 с).

## Этап 9 — Инцидент MCP (по требованию пользователя)

1. Диагностика: Tailscale и SSH на GMKtec исправны; remote mysw-mcp
   проверен по RECOVERY.md (64 инструмента, чистый stdio, smoke OK).
2. Вывод: умер stdio-процесс (ssh) на стороне Cherry Studio — «SDK MCP
   bridge» не перезапускает его (логи: REQUEST_TIMEOUT → CONNECTION_CLOSED).
3. Действия: перезапуск определения через mcp_manager (реестр активен),
   re-bind MCP на агента — bridge в текущей сессии не восстанавливается из
  нутри; требуется один клик в UI (Settings → MCP → перезапуск) или
   перезапуск приложения. Все серверные операции выполнены по тому же SSH.

## Этап 10 — Публикация и отчёт

1. mymp4: 2 коммита (e2e-портативность; QA-инструменты + документация 3.5.3
   + курируемые артефакты) → origin/main.
2. mysw_bot: 1 коммит (B5-тесты) → origin/main.
3. Final report — `final-report.md`.
