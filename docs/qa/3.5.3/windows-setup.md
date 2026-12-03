# 3.5.3 — Настройка локального окружения (Windows)

Все команды — на Windows-машине (AdeLF), PowerShell 7. Зависимости ставятся в
venv проектов, глобально ничего не устанавливалось.

## 1. Репозитории

```powershell
New-Item -ItemType Directory -Force ~\projects | Out-Null
cd ~\projects
git clone https://github.com/Andrew05812/mymp4.git
git clone https://github.com/Andrew05812/mysw_bot.git
```

Аутентификация GitHub — существующий credential manager Cherry Studio/Windows;
токены нигде не вводились повторно, credential helper не менялся.

## 2. mymp4 (tg-video)

```powershell
cd ~\projects\mymp4
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

- Python 3.12.4; ключевые пакеты: fastapi 0.165, uvicorn 0.55, Telethon 1.45,
  pytest 8.4, playwright 1.65.3, ruff 0.17;
- Chromium 159.0.8154.6 → `C:\Users\Andre\AppData\Local\ms-playwright\`
  (chromium + chromium-headless-shell, ~124 МБ).

## 3. mysw_bot

```powershell
cd ~\projects\mysw_bot
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r tests/requirements.txt
```

- python-telegram-bot 22.7 (socks, job-queue), psutil, docker, httpx[socks], pytest.
- Примечание: массовый `pip install -r …` в один приём иногда падал с
  `RecursionError` в gettext (платформенная странность pip на этой машине);
  установка по пакетам — стабильна. Это не баг кода проекта.

## 4. Docker (проверено, не обязателен)

Docker Desktop 29.8.1 работает: WSL2 (Ubuntu + docker-desktop), виртуализация
включена, `docker info` — linux/cgroupfs, compose v5.5.1. Docker используется
только как опциональный вариант изоляции (см. `qa-architecture.md`); нативный
путь — основной.

## 5. QA-команды

Основной интерфейс — `scripts/qa.py` (кроссплатформенный, stdlib-only) и
обёртка `scripts\qa.ps1`:

| Команда | Действие |
|---|---|
| `.\scripts\qa.ps1 up` | venv+Chromium при отсутствии, запуск фикстуры (127.0.0.1:8091), ожидание healthz |
| `.\scripts\qa.ps1 down` | остановка фикстуры по pid-файлу |
| `.\scripts\qa.ps1 status` | pid, healthz, пути (JSON) |
| `.\scripts\qa.ps1 reset` | down + очистка `.qa-runtime\work` + up (свежий seed) |
| `.\scripts\qa.ps1 test` | pytest unit/API (142 теста) |
| `.\scripts\qa.ps1 e2e` | c1c2 → c3c4 → user-session → edge (headed Chromium) |
| `.\scripts\qa.ps1 visual` | визуальная матрица 7 viewport × 2 темы + UX-проверки |
| `.\scripts\qa.ps1 report` | сводка по `docs/qa/<iter>/session.json|report.json|ux-report.json` |

Параметры: `--port 8091`, `--iter 3.5.3`, `--headless` (по умолчанию headed —
браузер виден в окне Windows).

## 6. Локальная тестовая БД

- Файл: `.qa-runtime\work\data\data.db` (создаётся фикстурой при каждом `up`;
  при `reset` — полностью сбрасывается). Production `data.db`,
  `session.session`, `.env` сервера **не используются** и не копировались.
- Миграции — те же, что в production (фикстура вызывает `Database` из
  `app.core.db`); данные — синтетический seed (9 источников, 4 категории,
  очередь, события); auth — реальный HMAC-проверка с фиктивным токеном
  `1000000001:e2e-visual-qa-token` (не секрет).
- Telegram-сеть не используется: `FakeClient` в фикстуре.

## 7. Telegram WebApp Emulator

- Локальный эмулятор — маршрут фикстуры `GET /qa?theme=light|dark&initdata=…`,
  который инжектит `window.Telegram.WebApp` (tests/e2e/telegram_mock.py):
  подписанный initData (HMAC по фиктивному токену), темы (CSS-переменные),
  viewport, запись SDK-вызовов в `window.__tgCalls`, события, close.
- Сценарий с явным initData и двумя темами: `tests/e2e/manual_session.py`
  (принимает `QA_APP_URL`, `QA_INITDATA`, `QA_OUT`) — пройден, видео сохранено.
- Что проверено через эмулятор: initData, темы, viewport, API, события,
  поведение форм. Проверка в реальном Telegram-клиенте в итерации не
  проводилась (production на сервере не трогался) — отдельно отмечено.

## 8. Память

- `C:\Users\Andre\projects\` — репозитории;
- `.qa-runtime/` (в mymp4, gitignored) — рабочая БД фикстуры, логи, pid;
- `docs/qa/3.5.3/` — артефакты (bulk gitignored, курируемое — в `curated/`);
- `C:\Users\Andre\qa-work\` — служебные логи внешних запусков (docker-демо).
