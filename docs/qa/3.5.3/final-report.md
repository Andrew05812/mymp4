# 3.5.3 — Итоговый отчёт

Дата: 2026-12-03. Исполнение: автономно, по фактам прогонов.

## Главное

**Подтверждённое место выполнения браузерных тестов: основной Windows-ПК
(AdeLF, Windows 11 Pro 26200, 15.3 ГБ RAM). Chromium 159.0.8154.6 из
`C:\Users\Andre\AppData\Local\ms-playwright\chromium-1255` (Playwright
Python 1.65.3), fixture-приложение на `127.0.0.1:8091`, headed-режим —
видимое окно Windows. Доказательство: `curated/probe.json` (hostname=AdeLF,
os=Windows-11, executable-путь) + скриншот. На GMKtec K12 Chromium,
Playwright и E2E больше не работают: QA-контейнеры и noVNC остановлены,
процессы отсутствуют (проверено `ps`), порты 6080/5900 закрыты.**

GMKtec K12 остался production-сервером: `tg-video.service` (7887d9c) и
`mybot` (4a1ff72) работают без единого перезапуска в ходе итерации.

## 1–3. Где выполнялись команды / инструменты

**До переноса:** браузерные и тяжёлые QA-прогоны — на GMKtec (compose `qa`:
fixture-контейнер :8092 + browser-контейнер Playwright/Chromium/noVNC,
Xvfb на хосте; `pytest` mysw_bot — в контейнере `test.sh`).

**После:** всё — на Windows: shell (Git Bash/PowerShell), venv, pytest,
Playwright, Chromium, Docker, артефакты. GMKtec — только read-only
проверки и штатная остановка старых QA-контейнеров по SSH/MCP.

| Инструмент | Где | Статус итерации |
|---|---|---|
| bash (MINGW64), PowerShell 7.6.5 | Windows, локально | основной канал разработки |
| Docker Desktop 29.8.1 (WSL2) | Windows, локально | работает (сборка + контейнерные тесты) |
| Playwright/Chromium | Windows, локально | основной браузерный QA (headed) |
| GMKtec DevOps MCP | mysw (stdio over SSH) | **деградирует в сессии**: удалённая часть исправна (64 инструмента, smoke OK), умер локальный stdio-процесс Cherry Studio («SDK MCP bridge», логи: REQUEST_TIMEOUT→CONNECTION_CLOSED); требуется перезапуск в UI (Settings → MCP). Все операции на сервере в итерации выполнены по тому же SSH-каналу |
| GitHub (git + credential manager) | локально → github.com | 3 публикации (см. 15) |

## 4. Docker Desktop и WSL

Docker Desktop 29.8.1: engine отвечает (linux, cgroupfs, ~7.4 ГБ RAM),
compose v5.5.1, WSL2 (Ubuntu + docker-desktop), виртуализация включена.
Ранее фиксированная проблема виртуализации **не воспроизведена**. Использовано:
сборка `mybot:qa-353` и 83 теста в контейнере (21.6 с, exit 0).

## 5. Локальные репозитории

- `C:\Users\Andre\projects\mymp4` — main, с HEAD GitHub 7887d9c (создан clone,
  полная история, без force);
- `C:\Users\Andre\projects\mysw_bot` — main, с HEAD GitHub 4a1ff72.

## 6. Локальная QA-инфраструктура

Нативный путь (основной): venv mymp4 (Python 3.12.4) + `fixture_app`
(реальный FastAPI + реальный фронтенд, disposable SQLite в `.qa-runtime/`,
фиктивный токен, без Telegram-сети) + Chromium headed + e2e-сессии +
`scripts/qa.py` (up/down/status/reset/test/e2e/visual/report) + `qa.ps1`.
Docker — опция (доказана). WebApp-эмулятор — локальный (`/qa` +
telegram_mock: initData, темы, viewport, SDK-вызовы). Тестовая БД — только
локальная; production-данные и секреты сервера не использовались и не
копировались.

## 7–8. Chromium и Playwright

Оба — на Windows (AdeLF), локальная установка ms-playwright. Headed-сессии
видны в окне Windows; matrix/UX — headless.

## 9–10. Тесты и регрессия

| Набор | Результат |
|---|---|
| mymp4 pytest | **142 passed** |
| mysw_bot pytest (нативно) | **83 passed** (78 штатных + 5 новых B5) |
| mysw_bot pytest (контейнер, Docker) | **83 passed** |
| visual (7 viewport × 2 темы) | **219/219**, 89 скриншотов |
| ux | **49/49** |
| C1 quick-add | **11/11** |
| C2 пауза/возобновление | **10/10** |
| C3 восстановление из бэкапа | **10/10** |
| C4 экспорт/импорт | **5/5** |
| C5 настройки очереди | **2/2** |
| C6 аудит | **3/3** |
| D6 дубликаты категорий | **4/4** + cleanup |
| B5 пауза очереди + аудит (бот) | **5/5** (новые воспроизводимые unit-тесты; до этого — только ручной scratch-прогон) |
| user journey | **25/25**, 0 console errors |
| edge | **21/21** |
| manual (WebApp-эмулятор, initData, 2 темы) | **passed** |

Реальные дефекты, найденные и исправленные в итерации:
1. **mymp4 e2e: запись отчётов без `encoding="utf-8"`** (10 мест) —
   сессии падали на Windows (cp1251) при эмодзи; исправлено;
2. **mysw_bot `make_task_id()`: коллизия id** при двух вызовах в одном
   часовом тике (sha1 от time.time()+pid, Windows ~15ms) — добавлен
   `os.urandom(8)` (формат 10 hex сохранён); тест усилен (серия 100 id),
   10 контрольных прогонов без падений.

## 11–12. QA на GMKtec: остановлено / осталось

Остановлено: `qa-qa-app-1`, `qa-qa-browser-1` (штатный `docker compose down`,
образы/конфиг/данные сохранены), хост-процессы Xvfb/x11vnc/websockify
(порты 6080/5900 закрыты). Осталось активным: `mybot`, `tg-ws-proxy-test`,
RailwayWizzard ×3, `samba`, `uptime-kuma` + `tg-video.service` (10 → 8
контейнеров, production без изменений, перезапусков не было).

## 13. Production (фактическое состояние)

- `tg-video.service`: active, 7887d9c, healthz `ok`, `telegram_connected: true`;
- `mybot`: Up, образ 4a1ff72;
- Публичный Mini App: 200 OK (59.9 КБ) — наблюдение: холодный ответ
  корневой страницы ~22 с (healthz мгновенный);
- production-БД, `session.session`, `.env` — не тронуты.

## 14. Скрипты и команды

`scripts/qa.py` (кроссплатформенный) + `scripts/qa.ps1`:
`up`, `down`, `status`, `reset`, `test`, `e2e`, `visual`, `report`
(параметры `--port`, `--iter`, `--headless`). Описание — в `windows-setup.md`.

## 15. Коммиты и публикации

- **mysw_bot**: `3.5.3: B5 queue-pause regression tests; make_task_id
  collision fix (time-tick flake)` — 3 файла (bot.py, test_helpers.py,
  test_b5_queue_pause.py) → origin/main.
- **mysw_bot** (доп., после миграции): `8f5db0e` — B-8 управление
  источниками в боте (top-N активность + пауза/возобновление на источник,
  аудит) и B-4 (кнопка Mini App на экране мониторинга) → origin/main,
  задеплоено на GMKtec (подробности: `bot-b8-b4.md`).
- **mymp4** (2 коммита):
  1. `3.5.3: e2e scripts portable for native runs (script-relative paths, utf-8 report writes)` — 10 файлов;
  2. `3.5.3: local Windows QA tooling (scripts/qa.py, qa.ps1, probe_env.py), iteration docs + curated artifacts` — qa-инструменты, `.gitignore`, `docs/qa/3.5.3/` (7 документов + курируемые артефакты).
- Ссылки на коммиты — в журнале сессии после push (HEAD mymp4/mysw_bot
  подтверждены `git ls-remote`).

## 16. Оставшиеся ограничения

1. **MCP-бренд Cherry Studio**: требуется один перезапуск MCP-сервера в UI
   (Settings → MCP → GMKtec DevOps) или перезапуск приложения; удалённая
   часть (mysw-mcp) полностью исправна и проверена по RECOVERY.md.
2. Real Telegram-клиент в итерации не использовался (production не
   трогался); WebApp API — через локальный эмулятор (отмечено в отчётах).
3. Наблюдение за публичным Mini App: медленный холодный ответ корневой
   страницы (~22 с) — кандидатура на отдельное небольшое расследование
   (Worker/Funnel), не блокер.
4. Диск C: ~7 ГБ: bulk-артефакты (видео, матрица) не коммитятся; при
   накоплении QA-данных нужен порядок чистки `.qa-runtime/`.
5. mysw-mcp не имеет GitHub-ремейка (отмечено в его RECOVERY.md) —
   восстановление только с диска сервера; не решено в этой итерации.
6. Старые раннеры `deploy/qa/run_*.sh` привязаны к путям GMKtec и не
   используются; удалены не были (сохранение для восстановления).

## Критерии готовности — сверка

Windows: ✅ оба репозитория локально, ✅ backend/frontend локально,
✅ тестовая БД локально, ✅ Chromium на Windows, ✅ Playwright локально,
✅ E2E локально, ✅ скриншоты локально, ✅ WebApp-эмулятор локально,
✅ QA поднимается/останавливается командами.
Сервер: ✅ production работает, ✅ браузеров/Playwright/E2E на GMKtec нет,
✅ QA-нагрузка устранена, ✅ production-данные не тронуты,
✅ непреднамеренных перезапусков не было.
Регрессия: ✅ C1–C6, ✅ D6, ✅ B5, ✅ user-journey повторно,
✅ результаты задокументированы.
