# 3.5.3 — Аудит инфраструктуры (фактическое расположение компонентов)

Дата: 2026-12-03. Все факты получены диагностикой, не предположениями.

## 1. Машины

| Машина | Роль | Ключевые факты |
|---|---|---|
| **AdeLF** (Windows) | Разработка и QA (новая основная) | Windows 11 Pro 26200, AMD Ryzen 7 5700U, 15.3 ГБ RAM, диск C: ~7 ГБ свободно. PowerShell 7.6.5, Git 2.54, Python 3.12.4, Node 26.13, Docker Desktop 29.8.1 |
| **mysw** (GMKtec K12) | Production | Ubuntu Server 24.04, аптайм 15+ дней, диск 914 ГБ (занято 38 ГБ). Production: `tg-video.service`, контейнер `mybot`, `tg-ws-proxy-test` (MTProxy), RailwayWizzard, Samba, Uptime Kuma |

## 2. Где исполняются инструменты Cherry Studio (проверено)

| Инструмент | Фактическое место исполнения | Как установлено |
|---|---|---|
| `bash` (MINGW64/Git Bash) | Windows AdeLF, локально | `hostname` → AdeLF, `uname` → MINGW64_NT-10.0-26200 |
| `powershell` | Windows AdeLF, локально | `$env:COMPUTERNAME` → ADELF, `$env:USERPROFILE` → C:\Users\Andre |
| Docker CLI | Docker Engine **Windows** (WSL2-бэкэнд), локально | `docker info`: ServerVersion 29.8.1, OSType linux, cgroupfs, ~7.4 ГБ RAM для engine. Виртуализация включена (HypervisorPresent=true) |
| Playwright/Chromium | Windows AdeLF, локально | `probe_env.py`: hostname=AdeLF, executable `C:\Users\Andre\AppData\Local\ms-playwright\chromium-1255\chrome-win64\chrome.exe`, версия 159.0.8154.6 |
| GMKtec DevOps MCP (`af355b93…`) | **GMKtec mysw**, удалённо | Определение: `ssh.exe -T -p 2222 adelf@100.116.158.118 "cd …/mysw-mcp && exec .venv/bin/python server.py"` (stdio over SSH, Tailscale) |
| GitHub (git) | Локальный git + credential manager; данные с github.com | `git ls-remote` из Windows; HEAD-ы совпали с эталонами 3.5.2 |
| automation MCP (browser/computer) | Локально (не использовалось в итерации) | — |

## 3. Локальные репозитории (после подготовки)

| Репозиторий | Путь (Windows) | HEAD | origin |
|---|---|---|---|
| mymp4 (tg-video) | `C:\Users\Andre\projects\mymp4` | 7887d9c (сходство с GitHub main подтверждено `git ls-remote`) | https://github.com/Andrew05812/mymp4.git |
| mysw_bot | `C:\Users\Andre\projects\mysw_bot` | 4a1ff72 (то же) | https://github.com/Andrew05812/mysw_bot.git |

Перед итерацией локальных копий **не было** — созданы свежим `git clone` (без force, история полная).

## 4. QA-инфраструктура, находившаяся на GMKtec (до переноса)

- Compose-проект `qa` (`/home/adelf/projects/tg-video/deploy/qa/docker-compose.yml`):
  - `qa-qa-app-1` — образ `mysw-qa-app` (python:3.12-slim + requirements), cmd `python tests/e2e/fixture_app.py --port 8092 --workdir /tmp/qa352`, `network_mode: host`;
  - `qa-qa-browser-1` — образ `qa-qa-browser` (базовый `qa340-playwright:1.65.2` + Xvfb + x11vnc + noVNC/websockify + fluxbox), noVNC на порту 6080, артефакты через bind-mount `docs/qa/3.5.2:/artifacts`;
- Хост-процессы QA: `Xvfb :99`, `x11vnc`, `websockify` (root), родитель — `tail -f /dev/null` от старого раннера;
- Скрипты раннеров: `deploy/qa/run_s7.sh`, `run_s7b.sh`, `run_user_session.sh` (жёстко привязаны к путям GMKtec — устарели для целей локального QA);
- `qa.env` — один параметр `QA_VNC_PASS` (секрет, в git не попадает, `.gitignore`).

Зависимости от сервера в конфигурации QA: абсолютные пути (`/work`, `/home/adelf/…`, `/artifacts`, `/tmp/qa352`), `network_mode: host`, `sys.path.insert(0, "/work/tests/e2e")` в e2e-скриптах, дефолты `QA_OUT=/artifacts/…`. **Никаких** зависимостей QA от production-данных: фикстура использует собственные SQLite и фиктивный bot-токен.

## 5. Production на GMKtec (read-only срез 2026-12-03)

- `tg-video.service`: active, commit 7887d9c, healthz `{"status":"ok","telegram_connected":true}`;
- `mybot`: Up, образ `mybot:4a1ff725c822` (= HEAD mysw_bot);
- `tg-ws-proxy-test`, RailwayWizzard (3), `samba`, `uptime-kuma` — без изменений;
- Публичный Mini App: `https://tg-video-proxy.andrey05812andrey05812.workers.dev/` → 200 OK (59.9 КБ HTML), `/healthz` через ту же цепочку — OK. Наблюдение: холодный ответ корневой страницы ~22 с (healthz мгновенный) — отметить для отдельного мониторинга, не дефект этой итерации.
- Прямой исходящий трафик сервера ограничен (net_check: api.telegram.org:443 — Network is unreachable): tg-video ходит в Telegram через Flowseal MTProxy `127.0.0.1:1443` — штатно.

## 6. Инцидент MCP (2026-12-03)

- Симптомы: tool-вызовы GMKtec MCP → `[harness] Not connected`; затем `Tool … is not available`; в логах Cherry Studio 18:49 `REQUEST_TIMEOUT` → `CONNECTION_CLOSED` («Failed to list tools»); процесс `ssh.exe` от Cherry Studio отсутствовал.
- Строки `harness`/`Not connected` **отсутствуют** в коде mysw-mcp — это ошибка локального «SDK MCP bridge» Cherry Studio, т.е. stdio-подпроцесс (ssh) умер/не перезапущен на стороне клиента.
- Дистанционная часть проверена по runbook `RECOVERY.md` (mysw-mcp): шаги 1–3 — OK; живой MCP-handshake по stdio: stdout чистый (только JSON-RPC), логи в stderr, `tools/list` = **64 инструмента**; smoke-тест (read-only) — exit 0, все вызовы `[OK]`.
- Вывод: сервер mysw-mcp и сеть (Tailscale, SSH ключ) исправны. Требовался перезапуск MCP-сервера в UI Cherry Studio (Settings → MCP); сессия не смогла сделать это изнутри. Все серверные операции итерации выполнены по тому же SSH-каналу, что использует MCP.
