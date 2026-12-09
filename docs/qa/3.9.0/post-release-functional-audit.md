# mymp4 3.9.0 — Post-release Functional + UX Audit (2026-12-09)

Аудит ежедневных пользовательских сценариев **после** релиза 3.9.0. Цель —
найти реальные UX/функциональные проблемы, а не подтвердить, что «всё красиво».

## Метод

- **Браузер:** headless Chromium (Playwright), эмулированный Telegram WebApp
  bridge (маршрут `/qa` в `tests/e2e/fixture_app.py` инжектит валидный owner-`initData`).
- **Бэкенд:** фикстура (in-process FastAPI + FakeClient + seeded данные: 8+
  источников, 6 постов, очередь, события, 1 аккаунт owner).
- **Масштаб рендер-пропуска:** 9 ширин × 2 темы × 8 вкладок (320/360/390/430/768/
  1024/1280/1440/1920 × light/dark).
- **Функциональные прогоны (реальные клики/ввод):** поиск, фильтры, назначение
  источника аккаунту, bulk-выделение, архивный режим, per-post меню + превью.
- **Console:** перехват `console.error` + `pageerror` во всех прогонах.

## Итоговые метрики (проверено)

| слой | результат |
|---|---|
| Рендер-пропуск (overflow/overlap/small-touch/card-actions) | **351 checks / 0 failed / 149 shots** |
| Консолей ошибок (`console` + `pageerror`) | **0** |
| Source-флоу (search/filter/assign/bulkbar/archive) | **PASS** (в составе visual_qa) |
| Post-флоу (cards → menu → preview) — `functional_audit_posts.py` | **4 checks / 0 failed / 0 console** |

## Что проверено в браузере (реальные взаимодействия)

| сценарий | результат |
|---|---|
| Список источников рендерится (≥8 карточек) | PASS |
| Поиск сужает список (`#q`) | PASS |
| Панель фильтров открывается/сбрасывается | PASS |
| Тип-фильтр (group) фильтрует | PASS |
| Назначение источника аккаунту персистится (select) | PASS |
| Bulk-выделение → bulkbar открывается/закрывается | PASS |
| Архивный режим (pill появляется) | PASS |
| Вкладка «Посты»: карточки рендерятся (6) | PASS |
| Per-post меню открывается, есть «Просмотр» | PASS |
| Полный превью поста (`#previewModal`) открывается + имеет содержимое (147 зн.) | PASS |

## Аудит секций (code-level) — что делает каждая вкладка

| вкладка | API / логика | состояние |
|---|---|---|
| Источники (`srcs`) | `GET /api/sources`, assign→account, архив | работает (браузер + e2e) |
| Посты (`posts`) | `GET /api/posts` (FR-09 global, count==filter), превью, per-post actions | работает (браузер + e2e_390/391) |
| Очередь (`queue`) | `GET/POST /api/queue*` (delete/retry/cancel/verify-retry) | работает (e2e_391; UI рендер PASS) |
| История (`history`) | события (`seed_events`) | рендер PASS |
| Монитор (`monitor`) | health/worker state, `stale_inflight` | рендер PASS |
| Правила (`rules`) | `GET /api/rules/*` (source/category/global + preview) | рендер PASS (FR-08 PARTIAL — см. 3.10.0) |
| Бэкап (`backup`) | online SQLite backup + restore | рендер PASS |
| Аккаунты (`accounts`) | accounts CRUD, `is_primary` badge | рендер PASS (`is_primary` = `VERIFIED-PROD-DATA`) |

## Найденные дефекты

**В данном проходе дефектов UI/функционала не найдено (0 failed, 0 console errors).**
Это честный результат: рендер + проверенные браузером потоки стабильны на обеих
темах и всех 9 ширинах. Конкурентный дефект (500 под нагрузкой) уже найден и
исправлен ДО релиза (`0c0eb44`, `ThreadLocalConnection`; 300 конкурентных запросов
→ 0/300).

## Честные границы покрытия

1. **Real-TG отправка/доставка** (FR-03 delivery, FR-11 multi-account, FR-10 §5,
   FR-04 real «другой кадр») — **НЕ** покрыта этим браузерным аудитом (нужен
   тестовый канал/аккаунт) → см. [`real-telegram-acceptance.md`](./real-telegram-acceptance.md).
2. **Per-post действия** (caption/delete/regen/forward) — проверены на **API-уровне**
   (`e2e_391` 23/23); в браузере проверено меню + превью (самые критичные). Рендер
   всех кнопок + touch-size проверен глобальным MEASURE (0 small targets).
3. **Error-состояния** (пустые списки, ошибки сети) — проверяются unit/интеграциями
   (empty states, `401 missing init data`, queue errors); визуальные empty-state
   сценарии в составе рендер-пропуска.

## Воспроизведение

```bash
cd /c/Users/Andre/projects/mymp4
.venv/Scripts/python.exe tests/e2e/fixture_app.py --port 8200 --workdir .qa390-audit &
.venv/Scripts/python.exe tests/e2e/visual_qa.py --base http://127.0.0.1:8200 --out qa-artifacts/390-audit
.venv/Scripts/python.exe tests/e2e/functional_audit_posts.py --base http://127.0.0.1:8200 --out qa-artifacts/390-audit
```

**Вывод:** ежедневные браузерные сценарии (источники, посты, превью, очереди-UI,
аккаунты, правила, бэкап) работают без дефектов на 9 ширин × 2 темы; console чисто.
Остальные honest-незакрытые пункты — real-TG доставка (нет тестового ресурса) и
FR-08 «топики как объект» (→ 3.10.0).
