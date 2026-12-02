# QA-среда MY SW BOT 3.5.1

Изолированная Docker-среда для пользовательского тестирования Mini App **без доступа к production**.

## Состав

`deploy/qa/docker-compose.yml` (2 контейнера):

| Контейнер | Образ | Назначение |
|---|---|---|
| `qa-qa-app-1` | `python:3.12-slim` | Backend-фикстура: FastAPI-приложение с фиктивными данными на порту `127.0.0.1:8092` |
| `qa-qa-browser-1` | кастомный (Chromium + noVNC) | Видимый браузер для ручного и автоматизированного E2E, `DISPLAY=:99`, артефакты в `/artifacts` |

## Изоляция от production

- Отдельная работающая копия приложения (`tests/e2e/fixture_app.py`) с **собственной БД** в `/tmp/qa352` внутри контейнера: production-файлы (`/home/adelf/projects/tg-video/data/*`) не трогаются.
- Порт QA `8092` привязан к `127.0.0.1` (host networking), извне недоступен.
- Telegram эмулируется: страница `/qa` подменяет WebApp API фиктивным клиентом (fake user, без реальных сообщений).
- noVNC защищён паролем из `deploy/qa/qa.env` (файл gitignored, в репозиторий не попадает).
- Нет общих томов с production; контейнеры не шарят очереди и сессии.

## Доступ

| Что | Адрес | Сеть |
|---|---|---|
| QA-приложение | `http://127.0.0.1:8092/qa` | только на сервере |
| Видимый браузер (noVNC) | `http://100.116.158.118:6080/vnc.html` | Tailscale, пароль из qa.env |
| Артефакты QA (скачать) | `http://100.116.158.118:8199/` | Tailscale, read-only |
| Production (контроль) | `http://127.0.0.1:8080/healthz` | только на сервере |

## Хэрнесы

- `tests/e2e/fixture_app.py` — фикстура (seed источников, очереди, событий).
- `tests/e2e/ux_qa.py` — 48 UI-проверок (включая viewport-matrix 320–768px, темы).
- `tests/e2e/user_session.py` — глубокая сессия «настоящего пользователя» с изменениями состояния, видео, трейсом, скриншотами.
- `tests/e2e/manual_session.py` — базовый обход всех вкладок.

## Управление

```bash
cd /home/adelf/projects/tg-video/deploy/qa
docker compose -f docker-compose.yml --env-file qa.env up -d --build   # старт
docker compose -f docker-compose.yml down                              # стоп
```

Перезапуск `qa-qa-app-1` пересоздаёт БД фикстуры (seed заново) — состояние тестов всегда предсказуемо.
