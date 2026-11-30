# MY SW BOT 3.4.0 — визуальный QA Telegram Mini App

Дата: 30.11.2026
Сервер: GMKtec K12 (mysw), Ubuntu Server 24.04.5
Mini App: https://tg-video-proxy.andrey05812andrey05812.workers.dev/
Исходники Mini App: /home/adelf/projects/tg-video, ветка main
Служба: tg-video.service, FastAPI на 127.0.0.1:8080
Бот-лаунчер: /home/adelf/projects/bots/mybot, репозиторий mysw_bot, HEAD 4fbb5cf (3.3.9)

## 1. Итог

| Проверка | До | После |
|---|---|---|
| Визуальная матрица | 204 проверки, 74 ошибки | 205 проверок, 0 ошибок |
| Пользовательский обход | — | 45 проверок, 0 ошибок |
| pytest (backend) | 118 passed | 118 passed |
| node (frontend) | 23 passed | 23 passed |
| node (Worker) | исходников нет | 6 passed |
| Контракт Worker ↔ Funnel | не проверялся | 12 проверок, 0 ошибок |

Скриншоты: docs/qa/3.4.0/curated (16 файлов, в Git).
Полные прогоны: .qa-out/v343 (89 файлов, локально, в Git не попадают).

## 2. Что проверялось

Production-контур (реальные HTTP-запросы):

- GET /healthz → 200, telegram_connected: true;
- GET / → 200, 50377 байт, text/html;
- GET /static/ui-ui.css → 200, etag, accept-ranges;
- Funnel origin и Worker отдают идентичный документ;
- Worker: Range → 206 + content-range, gzip, 307, 404, HEAD.

Mini App как пользователь (Chromium, fixture-бэкенд):

- 7 разрешений × 2 темы: 320x568, 360x640, 375x812, 390x844, 430x932, 768x1024, 1280x800;
- экраны: Источники, Очередь, История, Монитор, Правила, Резерв;
- сценарии: поиск, фильтры, переключение групп, выбор и массовые действия,
  архивирование и восстановление, категории (список, создание, валидация,
  подтверждение удаления), обновление данных, ошибка загрузки и повтор,
  состояния загрузки и пустых списков.

## 3. Границы проверки

Открытие внутри реального Telegram-клиента в этой сессии не выполнено.
Что это значит по пунктам:

- production URL проверен обычным HTTP-клиентом и Chromium;
- интерфейс проверен в Chromium на fixture-инстансе приложения;
- fixture подставляет window.Telegram.WebApp с initData, подписанным
  отдельным fixture-токеном, и синтетическую SQLite-базу;
- это эмуляция WebApp bridge, а не пользовательская сессия Telegram.

Поэтому утверждения ниже разделены:

- подтверждено: HTTP production, отрисовка и поведение фронтенда в Chromium,
  backend-тесты, Worker-контракт;
- не подтверждено: открытие внутри Telegram на реальном устройстве,
  поведение при mousedown/keyboard Telegram, реальные данные каналов.

## 4. Найдено и исправлено

| # | Дефект | Исправление | Доказательство |
|---|---|---|---|
| 1 | Поле поиска рисовалось нативным квадратным searchfield: игнорировало радиус, высоту и тёмную тему | appearance:none, 44 px, рамка темы, focus | before-320-sources / after-390-sources |
| 2 | Кнопки-иконки без границ сливались с фоном | рамка 1 px, active-состояние | after-390-sources |
| 3 | Навигация из шести разноцветных emoji | шесть SVG-иконок в текущем цвете темы | after-320-sources |
| 4 | История: технические коды (video.dead_letter, 3 attempts) и английские причины в основном тексте | причина по-русски, коды в свёрнутом блоке «Технические детали» | before/after-390-history |
| 5 | История: все статусы зелёные, включая ошибки | тон по типу события: bad / warn / ok / muted | after-390-history |
| 6 | Дублирование пояснения («Это видео уже...» и «Уже отправлено ранее») | показывается одна причина, если она уже объясняет событие | after-390-history |
| 7 | Очередь: подписи «доставка?», «ждёт повтора» обрезались и непонятны | «неясно», «ждут» + title; сырой статус убран под детали | after-390-queue |
| 8 | Счётчик автообновления «18:46» читался как время | «обн. 18:46», title/aria-label, пульс при обновлении, reduced-motion | after-390-sources |
| 9 | Резерв: жаргон «файл повреждён или не база», слабая кнопка | «копия повреждена», подсказка, primary «Создать копию», «Свободно X из Y» | after-390-backup |
| 10 | Правила: чекбоксы 18 px и область 32 px | 20 px, область 44 px; стрелка select по центру | after-390-rules |
| 11 | index.html ссылался на /static/ui-ui.css и /static/ui-ui.js, которых не было в Git | файлы добавлены в коммит; чистый деплой больше не отдаёт 404 | git show --stat |
| 12 | Корневые копии ui-ops.js, ui-ui.js.bak-before-fix и файлы *.mysw-bak-* | удалены; шаблон добавлен в .gitignore | git status |

## 5. Скриншоты

Все изображения в docs/qa/3.4.0/curated получены Playwright/Chromium
из работающего приложения, без ручной подмены.

| Файл | Экран | Размер | Тема |
|---|---|---|---|
| before-320-sources.png | Источники, до | 320x568 | светлая |
| before-390-history.png | История, до | 390x844 | светлая |
| after-320-sources.png | Источники | 320x568 | светлая |
| after-390-sources.png | Источники | 390x844 | светлая |
| after-390-dark-sources.png | Источники | 390x844 | тёмная |
| after-390-queue.png | Очередь | 390x844 | светлая |
| after-390-history.png | История | 390x844 | светлая |
| after-390-dark-history.png | История | 390x844 | тёмная |
| after-390-monitor.png | Монитор | 390x844 | светлая |
| after-390-rules.png | Правила | 390x844 | светлая |
| after-390-backup.png | Резерв | 390x844 | светлая |
| after-390-categories-open.png | Менеджер категорий | 390x844 | светлая |
| after-390-cat-form.png | Новая категория | 390x844 | светлая |
| after-390-filters-open.png | Фильтры | 390x844 | светлая |
| after-390-load-error.png | Ошибка загрузки | 390x844 | светлая |
| after-1280-sources.png | Источники | 1280x800 | светлая |

Отчёты: reports/visual-before-204checks.json, reports/visual-3.4.2-205checks.json,
reports/ux-3.4.2-45checks.json.

## 6. Как повторить

    cd /home/adelf/projects/tg-video
    .venv/bin/python -m pytest tests -q
    node --test tests/frontend/ui-logic.test.js tests/ui-ops.test.mjs
    docker run --rm --network host -v "$PWD:/work" -w /work \
      qa340-playwright:1.65.2 python3 tests/e2e/visual_qa.py --out /out
    docker run --rm --network host -v "$PWD:/work" -w /work \
      qa340-playwright:1.65.2 python3 tests/e2e/ux_qa.py --out /out
    cloudflare/tg-video-proxy/contract-check.sh

Fixture поднимается отдельно:

    .venv/bin/python tests/e2e/fixture_app.py --port 8091 --workdir /tmp/qa340-fixture

## 7. Оставшиеся проблемы и ограничения

1. Реальная сессия Telegram недоступна. Открытие Mini App из чата с ботом,
   safe-area, клавиатура и поведение на устройстве не подтверждены.
2. Запись в GitHub-репозиторий mymp4 запрещена deploy-ключом хоста:
   Permission to Andrew05812/mymp4.git denied to deploy key.
   Коммиты созданы локально; пуш требуется выполнить владельцу или добавить ключ.
3. Reference Worker в cloudflare/tg-video-proxy не задеплоен (нет доступа к
   аккаунту Cloudflare). Опубликованный Worker не изменялся.
4. Worker возвращает upstream Location без перезаписи. Для текущих маршрутов
   Mini App это не проявляется, но при своём домене потребует правки.
5. Полные прогоны (89 скриншотов) не коммитятся из-за размера; в Git только
   курируемая выборка и JSON-отчёты.
6. Форма правил длинная: «Сохранить» находится внизу и требует прокрутки.
   Кнопки уравнены по ширине, но sticky-панель не делалась.
7. Проверка на реальных данных каналов не выполнялась: fixture использует
   синтетические названия и ID.


## 8. Коммиты

- bfcc5c9 — темизация полей, SVG-навигация, читаемые Очередь/История/Резерв, файлы ui-ui.css/ui-ui.js в Git.
- a1e2e7f — reference-исходник Worker и contract-check.sh.
- этот коммит — fixture-стенд, visual/UX-прогоны, JSON-отчёты и курируемые скриншоты.
