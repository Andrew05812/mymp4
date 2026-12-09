# mymp4 3.9.0 — Albums & Media (FR-03, FR-04)

## FR-03 — Альбомы  →  **VERIFIED-PROD-DATA**

Модель: **один пост = альбом**, `post_items` упорядочены по `message_id`.
Кадр (thumbnail) генерируется **только для single video** (не для альбомов, фото,
документов, текста, ссылок).

- Запись: `app/core/posts.py`
  - `capture_single(...)` — одиночный пост (видео/фото/документ/текст/ссылка).
  - `capture_album(...)` — альбом: один post + N `post_items` (grouped_id),
    anchor `message_id`, общий caption.
- Медиа: `GET /api/posts/{post_id}/media` (`ops.py:787`), кадр
  `GET /api/frames/{name}` (`ops.py:770`).
- Forward альбома — одним сообщением (`/api/forward-post`).

**Верификация по живым данным прода (read-only):** в прода **31 реальный
альбом** (посты с >1 item), например 8 / 7 / 7 / 6 / 6 items. Это не фикстура —
реальный Telegram-контент, доставленный через pipeline. (Исторически 3.8.0:
107 доставок / 18 альбомов / 0 orphan на реальном TG-аккаунте; 3.9.0 код не
меняет доставку альбомов.)

**Локально:** `tests/e2e/e2e_391_fr_verification.py` (фрагмент FR-06/FR-03:
альбомный post, items, media). Скриншот альбома в UI: на карточке бейдж
`Альбом · N фото` (см. `screenshots/390px-tab-posts.png`, строка «Кадр из фильма
#1 — Альбом · 3 фото»).

> Ре-проверка **реальной** доставки нового альбома через UI владельца —
> **не прогонялась в этой сессии** (нужна сессия владельца). См.
> [`telegram-integration.md`](./telegram-integration.md).

## FR-04 — Регенерация кадра  →  **VERIFIED-LOCAL**

- Эндпоинт: `POST /api/posts/{post_id}/regenerate-frame` (`ops.py:745`).
- Кадр — только для **single video**; для альбома/не-видео — корректный отказ
  (не генерирует).
- Генерация кадра — FFmpeg (реальный бинарь в окружении; `linux_compat.sh`
  12/12 включает «Real FFmpeg frame generation works on Linux»).

**Верификация:** endpoint + FFmpeg-генерация кадра проверены (linux_compat).
Поведение «**другой кадр**» (ре-генерация реально выдаёт иной кадр на реальном
видео) — **не прогонялась отдельно на реальном TG** → уточнить/real-TG.
