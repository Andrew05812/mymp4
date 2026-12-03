# 3.5.3 — Результаты локальных тестов

Место выполнения: **Windows (AdeLF)**, fixture на `127.0.0.1:8091`,
Chromium headed (видимое окно). Все данные — фактические выходы прогонов
2026-12-03; артефакты в `docs/qa/3.5.3/` (курируемое — `curated/`).

## Сводка

| Набор | Среда | Результат |
|---|---|---|
| mymp4: pytest (unit/API) | нативный venv | **142 passed**, exit 0 |
| mysw_bot: pytest (весь штатный набор) | нативный venv | **78 passed** (22.5 с), exit 0 |
| mysw_bot: B5-тесты (новые, 3.5.3) | нативный venv, scratch-БД | **5 passed** (1.0 с) |
| visual: матрица 7 viewport × 2 темы × 7 экранов + flows | headless Chromium | **219 checks, 0 failed, 89 скриншотов** |
| ux: пользовательские UX-проверки | headless Chromium | **49 checks, 0 failed** |
| C1–C2 (quick-add, pause/resume) | headed Chromium | **C1 11/11, C2 10/10**, 0 console errors |
| C3–C6 (backup, export/import, settings, audit) | headed Chromium | **20/20**, 0 console errors |
| user session (глубокий user journey: категории, очередь, правила, бэкап, история) | headed Chromium | **25/25**, 0 console errors, 0 failed requests, video сохранён |
| edge (негативные кейсы, D6, idempotency, 404/500) | headed Chromium | **21/21**, 0 console errors |
| manual session (WebApp эмулятор: явный initData, light+dark, все вкладки) | headed Chromium | **passed**, 0 console errors, video сохранён |
| Docker QA (mysw_bot): сборка mybot:qa-353 + штатный набор в контейнере | Docker Desktop (WSL2) | см. ниже |

## Регрессия 3.5.2 (C1–C6, D6, B5)

| Функция | Проверка | Результат |
|---|---|---|
| C1 quick-add источника | c1c2: inline-валидация, unknown ref, already-listed, not-in-dialogs (честный toast), канал из диалогов аккаунта | 11/11 |
| C2 пауза/возобновление источника | c1c2: форма с длительностью, бейдж с дедлайном, resume, indefinite (∞), cleanup | 10/10 |
| C3 восстановление из резервной копии | c3c4: список копий, план (safety backup, шаги, rollback), отклонение повреждённой копии | 10/10 |
| C4 экспорт/импорт | c3c4: JSON shape, JSON/CSV toasts, импорт (+1 добавлено), видимость в состоянии | 5/5 |
| C5 настройки очереди | c3c4: сохранение, персистентность | 2/2 |
| C6 последние операции и аудит | c3c4: список, backup-операции, import-операция | 3/3 |
| D6 дубликаты категорий | edge: базовая категория, дубликат case/whitespace отклонён inline, rename на занятое имя отклонён, rename на уникальное OK, cleanup | 4/4 + cleanup |
| B5 пауза очереди + аудит (бот) | **новые unit-тесты** (tests/unit/test_b5_queue_pause.py): реальная SQL-команда бота прогнана на scratch-БД production-схемы — pause/resume, атомарная запись settings+admin_audit, readback, честный false при сбое хоста/чтения | 5/5 |
| B5 (доп.) | edge: `queue pause/resume idempotent`; user session: `queue pauses/resumes`; mymp4 pytest: audit-ассерции ops-теста (в составе 142) | passed |

Примечание по B5: до 3.5.3 проверка пути бота делалась вручную на scratch-БД
(документация 3.5.2). В 3.5.3 она переведена в воспроизводимые unit-тесты,
которые исполняются локально и никогда не трогают production-БД.

## Визуальная проверка (что именно видено)

- Размера проверены: 320×568, 360×640, 375×812, 390×844, 430×932, 768×1024,
  1280×800 — обе темы (light/dark), 7 вкладок каждая;
- Скрипты фиксаторов: horizontal overflow, мелкие элементы, пересечения,
  перенос кнопок действий (visual_qa.py) — 219/219;
- На 320px: нет горизонтального скролла, подписи навигации и кнопки listbar
  помещаются (ux_qa.py) — 49/49;
- Визуальный разбор ключевых скриншотов выполнен (probe, 320/390/430 light,
  768 dark, 1280 light/dark — в `curated/shots/`): интерфейс корректен,
  темы применяются, вкладки полные, ошибок рендера не обнаружено.

## Доказательство места выполнения браузера

`tests/e2e/probe_env.py` (headed) — вывод сохранён в `curated/probe.json`:

```json
{
  "hostname": "AdeLF",
  "os": "Windows-11-10.0.26200-SP0",
  "chromium_executable": "C:\\Users\\Andre\\AppData\\Local\\ms-playwright\\chromium-1255\\chrome-win64\\chrome.exe",
  "chromium_version": "159.0.8154.6",
  "base": "http://127.0.0.1:8091",
  "title": "tg-video"
}
```

На GMKtec после остановки QA: процессы chrome/Xvfb/websockify отсутствуют
(проверено `ps`), порты 6080/5900 закрыты.

## Docker QA (Windows)

Сборка production-образа mysw_bot локально (`docker build -t mybot:qa-353 .`)
и прогон штатного набора тестов в одноразовом контейнере (эквивалент
`scripts/test.sh`, тот же механизм, что на сервере): **83 passed in 21.6s**,
exit 0. Образ: `sha256:bb807fd2…`. Это подтверждает, что Docker Desktop на
Windows годится для изолированных QA-сборок; основной путь — нативный.

## Ограничения

- Real Telegram-клиент не использовался (production не трогался);
  WebApp API проверялся локальным эмулятором — помечено.
- mysw_bot `tests/ua` (live-crawl хоста) в локальном прогоне не изолирован
  отдельным режимом: штатный набор `pytest tests` на Windows прошёл целиком,
  live-сценарии в нём исполняются в sandbox-обёртке.
