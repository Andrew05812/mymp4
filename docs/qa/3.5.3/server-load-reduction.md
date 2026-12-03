# 3.5.3 — Снижение нагрузки на GMKtec

## Что удалялось (только QA-компоненты)

| Компонент | Тип | Действие | Восстановимость |
|---|---|---|---|
| `qa-qa-app-1` (mysw-qa-app) | docker-контейнер | остановлен и удалён штатным `docker compose -f deploy/qa/docker-compose.yml down` (без `-v`) | `docker compose up -d --build` в том же каталоге |
| `qa-qa-browser-1` (qa-qa-browser) | docker-контейнер | то же | то же |
| `Xvfb :99`, `x11vnc`, `websockify 6080` (root) | хост-процессы | завершились при остановке QA-сессии (родитель `tail -f /dev/null` от старого раннера); порт 6080/5900 закрыты | перезапуск по старому сценарию noVNC при необходимости |

**Не удалялось** (осознанно, для возможности восстановления):
- образы `mysw-qa-app`, `qa-qa-browser`, базовый `qa340-playwright:1.65.2`;
- `deploy/qa/` (compose, Dockerfile-и, раннеры, `.gitignore`, `qa.env`);
- рабочий каталог фикстуры `/tmp/qa352`;
- артефакты `docs/qa/3.5.2` в репозитории.

## Доказательства независимости от production (до остановки)

1. `grep -rn 8092` по `app/`, `app.py`, `config.py` — **нет ссылок**:
   production-код не обращается к QA-приложению;
2. `tg-video.service` работает на `127.0.0.1:8080` (отдельный порт,
   отдельный процесс, systemd);
3. `mybot` — host-сеть, образ production-коммита (4a1ff72), к QA-проекту
   отношения не имеет;
4. фикстура QA использовала собственные SQLite (`/tmp/qa352/data/data.db`)
   и фиктивный bot-токен — никаких соединений с production БД,
   `session.session` или `.env` сервера.

## Production до и после (read-only)

| Проверка | До остановки QA | После |
|---|---|---|
| `tg-video.service` | active | active |
| healthz `:8080` | ok, telegram_connected=true | ok, telegram_connected=true |
| git commit (tg-video) | 7887d9c, чистое дерево | без изменений |
| `mybot` | Up, mybot:4a1ff725c822 | Up (без перезапуска) |
| остальные контейнеры | railwaywizzard ×3, tg-ws-proxy-test, samba, uptime-kuma | те же, без изменений |
| активные контейнеры всего | 10 (вкл. 2 QA) | 8 (только production) |
| Xvfb/x11vnc/websockify | работали (10+ ч) | отсутствуют, порты 6080/5900 закрыты |
| публичный Mini App | 200 OK (59.9 КБ) | без изменений (перепроверка не требовалась: production не трогался) |

## Что теперь НЕ выполняется на сервере

- Chromium, Playwright, E2E, visual QA, user-journey-прогоны;
- `pytest` (любые тесты) — выполняются на Windows;
- `docker build` для QA;
- тестовые SQLite и volumes QA;
- длительные QA-сессии и массовые запросы;
- перезапуски production ради QA (в итерации перезапусков не было вовсе).

## Разрешённые операции на сервере в итерации (выполнено)

- read-only: статусы сервисов, healthz, git-состояние, `docker ps`, логи
  процессов, проверка публичного URL;
- штатная остановка исключительно QA-контейнеров + завершение QA-процессов
  хоста (после доказанной независимости);
- проверка работоспособности mysw-mcp по RECOVERY.md (read-only smoke) в
  рамках починки MCP.
