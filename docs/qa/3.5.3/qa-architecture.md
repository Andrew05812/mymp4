# 3.5.3 — Новая архитектура QA

## Принцип

Вся разработка и QA выполняются на основном Windows-ПК (AdeLF). GMKtec K12
остался production-сервером: на нём не запускаются браузер, Playwright, E2E,
тестовые сборки и тестовые БД. QA не зависит от сервера: фикстура, база,
браузер и все артефакты — локальные.

```
Windows (AdeLF)                                GMKtec (mysw)
┌────────────────────────────────────────┐     ┌──────────────────────────────┐
| репозитории (projects/mymp4, mysw_bot) |     | tg-video.service (8080)      |
| .venv (Python 3.12 + playwright)       |     | mybot (docker, 4a1ff72)      |
| fixture_app: 127.0.0.1:8091            |     | tg-ws-proxy-test (MTProxy)   |
|   реальный FastAPI + реальный фронтенд |     | RailwayWizzard/Samba/Kuma    |
|   disposable SQLite (.qa-runtime/work) |     |                              |
|   фиктивный токен, FakeClient (no TG)  |     | [QA-контейнеры: ОСТАНОВЛЕНЫ] |
| Chromium 159 (ms-playwright, headed)   |     | [Xvfb/noVNC: остановлены]    |
| e2e-сессии, visual, ux, edge, manual   |     |                              |
| scripts/qa.py (up/down/status/reset/   |     |                              |
|   test/e2e/visual/report)              |     |                              |
| Docker Desktop 29.8.1 (опция)          |     |                              |
└────────────────────────────────────────┘     └──────────────────────────────┘
            read-only проверки + штатный deploy по необходимости (SSH/MCP)
```

## Компоненты

### Фикстура (tests/e2e/fixture_app.py)

Запускает **реальное** приложение (`app.api.build_app`) и **реальный**
фронтенд (`index.html` + `static/*.js`) поверх одноразовой SQLite с
синтетическими данными. Auth — реальная HMAC-проверка Telegram WebApp с
фиктивным токеном; Telegram-сеть не используется (`FakeClient`). Маршрут
`/qa` инжектит Telegram WebApp mock (эмулятор: initData, темы, viewport,
SDK-вызовы, события).

- Запуск: `python tests/e2e/fixture_app.py --port 8091 --workdir <dir>`
  (порт 8091 — локальная конвенция; production на 8080 на сервере —
  конфликтов нет);
- При старте workdir полностью пересоздаётся (детерминированный seed) —
  это и есть «сброс тестовой БД».

### Браузер

- Playwright Python 1.65.3, Chromium 159.0.8154.6, установлен локально
  (`ms-playwright`);
- Пользовательские сценарии (user_session, c1c2, c3c4, edge, manual) —
  **headed** (`headless=False`): видимое окно Windows;
- Визуальная матрица и UX-прогонки — headless (7 viewport × 2 темы × 7
  экранов + flows);
- Логи: console errors, failed requests, bad responses собираются в каждую
  сессию; скриншоты, video, trace — в `docs/qa/3.5.3/<session>/`.

### Управление (scripts/qa.py + scripts/qa.ps1)

Один инструмент на весь цикл: `up / down / status / reset / test / e2e /
visual / report`. Свойства:

- создаёт venv и ставит зависимости/Chromium при отсутствии (идемпотентно);
- пишет pid-файл в `.qa-runtime/`, корректно останавливает фикстуру;
- не содержит секретов, не обращается к production, локальные пути;
- exit codes корректны (можно использовать в CI/скриптах);
- кроссплатформенный (Windows/Linux), Windows-обёртка — тонкая.

### Docker (опциональный режим)

Docker Desktop на Windows работает; для mysw_bot штатный `scripts/test.sh`
(тесты в одноразовом контейнере на production-образе) воспроизведён локально:
`docker build -t mybot:qa-353 .` + `docker run … pytest tests -q`. Docker не
требуется для основного пути QA — это резервный режим изоляции.

## Портативность e2e (изменения 3.5.3)

1. `sys.path.insert(0, "/work/tests/e2e")` → путь относительно файла скрипта
   (user_session, edge_session, manual_session) — скрипты исполняются и под
   Docker (`/work`), и нативно;
2. `fixture_app.py --workdir` дефолт → `tempfile.gettempdir()/qa-fixture`
   (вместо `/tmp/qa340-fixture`);
3. `pixel_check.py --root` дефолт → корень репозитория (вместо `/work`);
4. **Все** записи JSON-отчётов — с `encoding="utf-8"` (10 мест): нативный
   Windows (cp1251) ронял сессии на эмодзи/кириллице в `ensure_ascii=False`;
   на Linux это замалчивалось UTF-8 по умолчанию. Зафиксирован как
   переносимостный дефект, исправлен.

## Что перенесено, что осталось

- Перенесено на Windows: fixture-приложение, тестовая SQLite, Chromium,
  Playwright, все e2e-сессии, визуальные прогоны, unit/integration pytest,
  управление QA, артефакты.
- Осталось на GMKtec (production): tg-video.service, mybot, MTProxy,
  остальные сервисы; механизм deploy и rollback (не трогался).
- Остановлено на GMKtec (QA): контейнеры `qa-qa-app-1`, `qa-qa-browser-1`
  (штатный `docker compose down`; образы, конфиг `deploy/qa`, `/tmp/qa352`
  сохранены для восстановления), хост-процессы Xvfb/x11vnc/websockify
  (порты 6080/5900 закрыты).

## Ограничения

- Реальный Telegram-клиент для проверки Mini App в итерации не использовался
  (production не трогался); проверки WebApp API — через локальный эмулятор
  (`/qa` + telegram_mock), что в отчётах помечено отдельно.
- Сеть Windows→Tailscale при простаивании туннеля просыпается не мгновенно:
  первое соединение MCP/SSH после idle может быть медленным (понаблюдено при
  инциденте MCP).
- Диск C: ~7 ГБ — запас на артефакты ограничен; bulk-артефакты (видео,
  матрица) не коммитятся, в репозиторий — только курируемый набор.
