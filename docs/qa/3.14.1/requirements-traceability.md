# 3.14.1 — Requirements Traceability (FR-01…FR-11, исправленная нумерация)

**Авторитет нумерации — матрица 3.13.0** (`docs/qa/3.13.0/requirements-traceability.md`):
FR-01 ссылки/навигация, FR-02 очередь, FR-03 альбомы, FR-04 кадры, FR-05 подписи,
FR-06 предпросмотр, FR-07 действия над публикацией, FR-08 топики/фильтры,
FR-09 каталог, FR-10 парольный доступ, FR-11 многоаккаунтность.

Документ 3.14.0 (`docs/qa/3.14.0/requirements-traceability.md`) слил FR-01/FR-02
и сдвинул нумерацию (queue→FR-03 и т.д.). Это ошибка версионирования требований:
**определения FR не меняются задним числом**, 3.14.1 возвращает каноническую
нумерацию 3.13.0. Матрица 3.14.0 остаётся как исторический артефакт со своим
внутренним соответствием тем.

Статусы: **VERIFIED** (тесты + evidence), **VERIFIED-WITH-LIMITS** (работает,
ограничения перечислены), **NOT_TESTED**, **BLOCKED_OWNER** (нужны действия
владельца: физический Android/Telegram WebView, второй реальный аккаунт).

## Сводная карта FR на 3.14.1

| FR | Название (канон 3.13.0) | Статус 3.14.1 | Что изменилось в 3.14.0/3.14.1 |
|---|---|---|---|
| FR-01 | Гиперссылки и навигация | VERIFIED-WITH-LIMITS | без изменений кода; регрессия зелёная; лимит: живость ссылок на удалённые сообщения не проверяется (документировано в 3.13.0) |
| FR-02 | Полноценное управление очередью | VERIFIED | без изменений; регрессия зелёная |
| FR-03 | Альбомы целиком | VERIFIED-WITH-LIMITS | без изменений ядра; 3.14.1: entities passthrough для локальных медиа-альбомов (подпись первого текста); лимиты 3.13.0 (legacy фотоальбомы не в очереди) сохраняются |
| FR-04 | Случайный кадр + регенерация | VERIFIED | без изменений; регрессия зелёная (server 409 на параллельную регенерацию) |
| FR-05 | Настройка описания/подписи | VERIFIED-WITH-LIMITS | **3.14.1**: passthrough Telegram-entities для байт-идентичной подписи (закрывает T1.7 из 3.13.0 для неотредактированного случая); счётчик длины считает кодовые точки (emoji больше не завышается); лимит: отредактированная/шаблонная подпись — literal plain text (см. editor-acceptance.md, раздел решения) |
| FR-06 | Точный предпросмотр публикации | VERIFIED-WITH-LIMITS | **3.14.1**: строка «форматирование оригинала в custom-отправке: PARTIAL/LIMITATION» закрыта для неотредактированных подписей (entities уходят как есть, `parse_mode=None`); preview==send регрессионно подтверждён (единый рендерер не тронут) |
| FR-07 | Полноценные действия для каждой публикации | VERIFIED | **3.14.1**:Editor — честный счётчик кодовых точек; browser E2E фазa H (многократное открытие редактора, чистое состояние); остальные действия без изменений |
| FR-08 | Топики, типы контента, фильтры | VERIFIED | без изменений; регрессия зелёная |
| FR-09 | Глобальный каталог и предыдущие публикации | VERIFIED | без изменений; регрессия зелёная;perf-guard поиска медиана-из-5 @75мс (3.14.0) |
| FR-10 | Доступ по паролю | VERIFIED-WITH-LIMITS | 3.14.0: owner-менеджмент (gate/change/revoke, UI на вкладке «Доступ»); **3.14.1: first-time «Задать пароль» в UI (bootstrap/reset через существующий `/api/auth/set-password`), полный UI-E2E матрицы операций (12 проверок, Playwright)**; лимиты: отдельный визуальный маркер «обрезано» у подписей (FR-05) не добавлен |
| FR-11 | Многоаккаунтность reading-аккаунтов | BLOCKED_OWNER | без изменений кода; реальная двухаккаунтная приёмка и Android WebView-приёмка требуют владельца (сценарий: `docs/qa/3.13.0/android-acceptance.md`) |

## Дельты 3.14.1 по каноническим FR

### FR-05/FR-06 — entities (закрытие T1.7 3.13.0)

- `app/core/post_render.py::entities_for_send(original_text, entities, final_text)`:
  source-entities передаются **только** если финальная подпись байт-идентична
  исходному тексту и все offsets валидны (целые, в диапазоне). Иначе — `None`
  (plain text, `parse_mode=None`).
- `_forward_custom` (app/api/ops.py): `formatting_entities` на всех четырёх путях
  отправки (локальный альбом, telegram-альбом через первую подписанную item,
  текст/ссылка, видео primary+secondary), гейт `_passthrough_possible`
  (`not caption_explicit and no caption_template`), best-effort `_src_message()`
  никогда не бросает.
- Обоснование решения (полностью — в `editor-acceptance.md`): произвольный
  пользовательский текст нельзя корректно отобразить на offsets оригинальных
  entities; молчаливый markup-синтаксис сломал бы literal `*_~` у существующих
  подписей. Поэтому: identical → passthrough, edited → literal plain text.
- Тесты: `tests/test_editor_entities_3141.py` — 10/10 (unit offsets + API-level:
  passthrough, plain fallback, template-режим никогда без entities, гонка
  resolve → деградация в plain).

### FR-10 — password management полнота (§2 задания)

- 3.14.0 backend (owner-gated `/api/auth/settings|gate|change-password|revoke-others`)
  и UI-блок `#accessPwd` — без изменений.
- **3.14.1 gap closed**: при `password_configured:false` блок показывает
  «Задать пароль» → модалка `#spwModal` (new+confirm, min 8) →
  `POST /api/auth/set-password` (owner identity-gated bootstrap/reset, argon2id,
  сбрасывает lockout).
- UI E2E (Playwright, фаза A, 12 проверок): set-button visibility, короткий
  пароль отклонён, mismatch отклонён, first-set, wrong-old отклонён, change
  success, gate off, gate-off сохраняет пароль, gate on, revoke-others.
  Gate-off ≠ public: серверная сторона проверена API-тестами 3.14.0
  (`test_auth_mgmt_3140`, 12) — allow-list+lockout перепроверяются.

### FR-07 — editor (задание §3)

- Счётчик: кодовые точки (`Array.from(rendered).length`) вместо UTF-16 `.length`.
- Режимы, шаблоны, preview==send, unicode — регрессия 3.13.x зелёная
  (единый рендерер не менялся в 3.14.x).
- Browser E2E фаза H: многократное открытие редактора без утечек состояния
  (`editor_reopen_clean`).
- Остальные сценарии §3 (отмена, восстановление оригинала, поведение при ошибках
  API) — покрыты существующим набором 3.13.x; в `editor-acceptance.md` дана
  полная карта «требование → тест».

## Сквозные проверки release gate

- Windows pytest: см. `test-evidence.md` (полный прогон 3.14.1).
- Linux Docker pytest: EXIT-код авторитетен (summary line не печатается).
- Frontend node: `node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs`.
- Browser E2E 3.14.1: `tests/e2e/e2e_3141_reliability.py` — 28/28, RC=0
  (verdict: `qa-artifacts/3141/browser_e2e_verdict.json`, локально, gitignored).
- Секреты: ни в одном артефакте нет initData/токенов/паролей; диагностика
  клиента пишет только method/path/status/ms.

## Честный остаток (незакрытое)

1. **FR-11 real two-account acceptance — BLOCKED_OWNER** (второй reading-аккаунт
   владельца; сценарий готов).
2. **Android Mini App acceptance (реальный Telegram WebView) — BLOCKED_OWNER**
   (там же проверяются DOM-пути video watchdog/авто-восстановления; в браузере
   Chromium они кодовы-проверены и unit/browser-протестированы, но реальный
   Android WebView — отдельная приёмка).
3. Отредактированная подпись кастомной отправки — plain text (решение, не баг;
   documented in editor-acceptance.md).
4. `truncated` без отдельного UI-маркера (урезано честно, счётчик есть).
5. Worker B Cloudflare TLS incident — внешний, не mymp4 (документировано в
   FACT/отчётах; чинить вне зоны ответственности).