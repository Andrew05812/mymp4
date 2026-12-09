# mymp4 3.9.0 — Captions & Preview (FR-05, FR-06, FR-07)

## FR-05 — Подписи: один рендерер, preview == applied  →  **VERIFIED-LOCAL**

- **Единый** рендерер: `app/core/post_render.py` → `render_post_caption(post, *,
  vars_)` (line 32). И **превью** в приложении, и **фактическая отправка**
  вызывают одну и ту же функцию → то, что видно в превью, **ровно то**, что
  отправится.
- **Редактирование:** `PUT /api/posts/{post_id}/caption` (`ops.py:725`) с режимами
  `keep` / `replace` / `prepend` / `append` / `remove` (+ опц. `template`).
- `POST /api/rules/preview` (`ops.py:348`) — предпросмотр подписи по правилам
  до применения.

**Верификация:** `e2e_391` (фрагмент подписи) + unit. Гарантия «preview ==
applied» — архитектурная (один рендерер), подтверждена тестом на идентичность
выхода превью и отправки.

## FR-06 — Полный превью поста  →  **VERIFIED-LOCAL**

`GET /api/posts/{post_id}` (`ops.py:694`) возвращает полный пакет:
`source`, `link` (честная, по FR-01), `rendered_caption` (текст + vars) и все
`items` (для альбома — все, в порядке `message_id`). UI — превью-модал.

**Верификация:** `e2e_391` + `e2e_392` (post-detail: source, link,
rendered_caption, items).

## FR-07 — Per-post действия  →  **VERIFIED-LOCAL**

Каждый пост поддерживает 4 действия (эндпоинты в `app/api/ops.py`):

| действие | эндпоинт |
|---|---|
| редактировать подпись | `PUT /api/posts/{id}/caption` |
| удалить пост | `POST /api/posts/{id}/delete` |
| регенерировать кадр | `POST /api/posts/{id}/regenerate-frame` |
| forward (отправить в канал) | `POST /api/forward-post` (`ops.py:827`) |

**Верификация:** `e2e_391` (delete → пост исчезает из списка; caption-редакт;
forward). UI: карточка поста + overflow-меню «⋯» (см. `screenshots/390px-tab-posts.png`).

## Совместимость с FR-08/FR-09

Подписи (FR-05) применяются в рамках правил (FR-08, `/api/rules/*`), превью (FR-06)
доступно и из глобального каталога (FR-09), и из истории источника — один и тот
же `render_post_caption`.
