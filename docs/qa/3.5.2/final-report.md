# Итерация 3.5.2 MY SW BOT — финальный отчёт

Дата: 2026-12-03. Продукт: tg-video (mymp4) + mysw_bot (mybot).
Цель: функциональная полнота. Итог: **все обязательные пункты закрыты,
оба продукта опубликованы в main и задеплоены на GMKtec, production
проверен**.

## 1. Инвентаризация
- `/home/adelf/projects/tg-video` (FastAPI + Telethon, SQLite, Mini App)
  и `/home/adelf/projects/mysw_bot` (python-бот, Docker) — код, API,
  UI, сервисы, деплой-механики.
- Production: `tg-video.service` (127.0.0.1:8080), контейнер `mybot`,
  Cloudflare Worker-прокси, Flowseal MTProxy.
- Результат: `functionality-map.md` (30 функций, классификация A/B/C/D).

## 2. Карта функциональности
`functionality-map.md` — полный список возможностей, их статус в боте /
Mini App, способ реализации, верификация; разрывы C1–C6, B4/B5/B8,
дефекты D6/D7/D8.

## 3. Исследование сценариев (Docker QA, Playwright/noVNC)
Docker-окружение `deploy/qa` (fixture-приложение production-семантики +
Chromium/noVNC). Сессии: user_session (25 шагов), ux_qa (49), visual_qa
(219, 89 скриншотов, ширина 320–768px), edge_session (21), c1c2 (21),
c3c4 (20). Скриншоты/видео/трейсы — в `docs/qa/3.5.2/`
(сырые — git-ignored, curated — в `curated/`).

## 4. Исправленные дефекты
- **D6** дубликаты категорий: 409 при создании/переименовании
  (нормализация trim+casefold), UI-валидация; pytest + E2E.
- **D7** «правила не работают» — **не дефект**: RuleResolver.effective
  применяется в processor (документировано).
- **D8** (найден в ходе 3.5.2): QA-fixture/pytest трогали
  production-пути backup — изолированы (workdir/tmp).
- **B5** (bot): пауза очереди — хрупкий прям write без аудита и
  проверки → атомарная транзакция (upsert + admin_audit), readback,
  честный ответ пользователю; API tg-video тоже теперь пишет аудит.
  Полный переход бота на HTTP API ограничен auth-моделью (initData
  владельца); расширение auth = отдельное решение владельца.

## 5. Развитие Mini App (действия из бота → Mini App)
- **C1** быстрое добавление источника (честные состояния: добавлен /
  уже есть / не найден в диалогах).
- **C2** пауза/возобновление источника (1ч/6ч/12ч/24ч/∞, бейджи,
  состояние из API).
- **C3** восстановление из бэкапа: список копий, «Восстановить» →
  подтверждение → план (safety-копия, шаги, откат) / ошибка integrity.
- **C4** экспорт JSON/CSV + импорт JSON (сводка +N/обновлено/конфликты).
- **C5** настройки очереди (параллельность, попытки, AI).
- **C6** read-only «Последние операции» (аудит, 20 записей).

## 6. UX и визуальная полировка
Адаптивность 320–768px (visual_qa), единая стилистика (системные
CSS-переменные/темы), состояния: empty (нет данных), loading, error
(честные тосты, без маскировки ошибок успехом), подтверждения
деструктивных действий, бейджи/тайм-стемпы.

## 7. Циклы стабилизации
Каждая итерация: код → pytest → E2E-сессия → полная регрессия →
документы → commit/push. Итоговые зелёные прогоны:
- pytest: **130/130** (mymp4), **78/78** (mysw_bot, test.sh).
- E2E: user 25/25, ux 49/49, visual 219/219 (89 shots), edge 21/21,
  c1c2 11/11+10/10, c3c4 20/20; console errors 0, bad responses 0.

## 8. Публикация и деплой
- **mymp4 main**: 14b9f06 (C1/C2/D6), 5b1382f (C3–C6/D8), 5d032fc
  (аудит queue pause/resume) — подтверждено `git ls-remote origin main`.
- **mysw_bot main**: 4a1ff72 (B5) — подтверждено ls-remote.
- **tg-video.service**: запущен на 5d032fc; healthz
  `{"status":"ok","telegram_connected":true}`; queue worker started;
  восстановление очереди при старте (recover) в коде подтверждено.
- **mybot**: DEPLOYMENT SUCCESS 4a1ff725c822 (running, 0 restarts,
  HOST_SSH OK, TELEGRAM_API OK; rollback-контейнер сохранён).
- **Публичный доступ**: Worker /healthz ok; Mini App / и
  /static/ui-ops.js → HTTP 200.

## 9. Остатки (осознанные, не блокирующие)
- B4 (бот: мониторинг дублирует очередь) и B8 (бот: top-N источников)
  — low-priority, опциональные; вне scope функциональной полноты.
- Переход mysw_bot на HTTP API tg-video требует согласованного
  расширения auth (service-токен) — решение владельца.
- Секреты/runtime-данные (.env, session.session, data.db, WAL) не
  затрагивались; production-данные не менялись (дублей категорий нет,
  миграции не требовалась).
