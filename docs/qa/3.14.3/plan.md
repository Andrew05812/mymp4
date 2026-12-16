# MYMP4 3.14.3 — план: security hardening, stream timing accuracy, final acceptance

Ветка: `fix/3.14.3-security-stream-acceptance` (от фактического `origin/main`).

## §1 Baseline (независимо проверено, НЕ по отчёту прошлого агента)

| Факт | Значение (проверено командой) |
|---|---|
| `release_code_commit` (код+версия 3.14.2) | `57aa3499b9fca61c76447655b4512ff4bd870d53` |
| `main_head_commit` (на старте 3.14.3) | `b7a45713d8a320148bd4ab27bbac1827c85e0be9` (docs-only дельта поверх 57aa349) |
| `production_commit` (копия сервера) | `57aa3499b9fca61c76447655b4512ff4bd870d53` (git rev-parse на сервере) |
| Служба | `tg-video.service` active, NRestarts=0 |
| Версия, которую обслуживает прод | `v=3.14.2` в index.html; `__version__ = "3.14.2"` в коде |
| argon2-cffi в прод-venv | 25.1.0 (importlib.metadata) |
| Схема SQLite | v13, queue=988 |
| Бэкап | `tg-video-20261216-004637-pre3142.sqlite3` + code-tar (существуют) |
| Telegram connectivity на старте | healthz ok, telegram_connected=true; Flowseal: ~18 обрывов/10 мин (деградация) |

SHA `57aa349` и `b7a4571` НЕ взаимозаменяемы: 57aa349 = версия+код+docs §9 3.14.2,
b7a4571 = финальный отчёт 3.14.2 (только docs). Прод находится на 57aa349.

Прошлые исправления 3.14.2 подтверждены в коде и тестах (не переписывались):
UTF-16 entities (post_render.py), sequential FakeClient chunks, `_remountResuming`
ticket-ветка, Argon2id-зависимость, stage-диагностика 3.14.2.

## Таблица задач

| # | Задача | Статус | Коммит |
|---|---|---|---|
| §2 | Argon2id fail-closed: нет тихого PBKDF2-downgrade; 503 при недоступности; legacy verify сохранён | DONE | `a370e8f` |
| §3 | Точная stage-диагностика: 9 событий от route_entry до asgi_send; Telethon 1.45 изучен фактически | DONE | `eab08d4` |
| §4 | E2E аудит D/E/F/G; E3 mid-stream → честный NOT_TESTED с доказательствами; 2 полных прогона | DONE | (commits §4/§8) |
| §5 | Аудит логики стриминга — дефектов не найдено (таблица в streaming-acceptance.md) | DONE | — |
| §6 | Прод-приёмка: повторные зонды | блокируется сетевой доступностью сервера (см. production-ttfb-analysis.md) | — |
| §7 | Парольная поверхность после §2 — регресс 57+9 тестов | DONE | — |
| §8 | Полный регресс | DONE (test-evidence.md) | — |
| §9/§10/§11 | Документация, деплой, отчёт | DONE | (docs commit) |