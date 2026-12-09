# mymp4 3.9.0 — User Scenarios (end-to-end)

## S1. Новый пользователь получает доступ (FR-10)
1. Открывает Mini App (Telegram) → валидный `initData` (HMAC-SHA256, BOT_TOKEN).
2. Нет активного grant → **password screen** (`POST /api/auth/verify`).
3. Вводит **общий пароль** (в body) → grant **7 дней** → `GET /api/posts` (200).
4. **Ошибочный ввод × 5** → lockout 60 с → дальше лестница до 7 дн.
5. **Оператор отзыв** (`POST /api/access/users/{id}/revoke`) → `is_access_granted`
   сразу False → API 401 (немедленный блок).

## S2. Владелец заходит (owner, always allowed)
1. `initData` с user_id == `OWNER_ID` → `state_of = owner` → доступ без пароля.
2. Видит **Доступ** (admin): allow-list / revocation, `POST /api/auth/set-password`.

## S3. Глобальная история постов (FR-09)
1. Открывает вкладку **«Посты»** → глобальный каталог (все источники).
2. Поиск по `q`, фильтр по источнику/типу → **count == len** (`_where_posts`).
3. Клик по карточке → **превью** (source, честная ссылка, rendered_caption, items).
4. **Forward** (`POST /api/forward-post`) → отправка в канал.

## S4. Навигация к оригиналу в Telegram (FR-01)
1. В post-detail → **честная ссылка**: публичный канал →
   `https://t.me/<user>/<msg>`; приватный → `url=None` + reason (в-app fallback).
   **Никаких выдуманных URL.**

## S5. Управление очередью (FR-02)
1. «Очередь» → counts/статусы.
2. **Cancel** pending → 200; **cancel `sending`** → отказ (безопасный cancel).
3. **Retry** `dead_letter` → 200; **bulk retry** (список id).
4. **verify-retry** `delivery_unknown` → повтор с проверкой.
5. Пауза/resume всей очереди.

## S6. Альбом (FR-03)
1. Источник публикует альбом → pipeline: `capture_album` (1 post + N items по
   `message_id`).
2. «Посты» → карточка `Альбом · N фото` → превью (все items) → forward одним сообщением.
3. **В проде:** 31 реальный альбом (read-only подтверждено).

## S7. Подпись (FR-05)
1. Post-detail → «изменить подпись» → `keep/replace/prepend/append/remove`.
2. **Превью** (`render_post_caption`) == то, что **отправится** (один рендерер).

## S8. Регенерация кадра (FR-04)
1. Single video → «новый кадр» → `POST /api/posts/{id}/regenerate-frame` →
   FFmpeg → новый кадр. (Альбом/не-видео — корректный отказ.)

## S9. Аккаунты (FR-11)
1. «Аккаунты» → основной помечен **is_primary** (кнопка «Удалить» скрыта).
2. Добавить reading-аккаунт → каталог дедупликация по `channel_id`, история не
   трогается.
3. Удалить reading-аккаунт → источники **переназначаются** на основной, история
   (events/delivered) **не удаляется**.

## S10. Бэкап (надёжность)
1. «Резерв» → список бэкапов. **Create** → online backup + integrity check +
   атомарный rename. **Restore** → проверка (не ломает live-БД).
2. **В проде:** daily 03:15, timer активен, новый бэкап восстановим.

## S11. Мониторинг / worker-stall (§8)
1. «Монитор» → статус; если воркер завис (lease истёк) → `stale_inflight` +
   **UI-баннер** «зависший воркер» (не «ложно-здоров»).

## Что НЕ проверялось end-to-end (честно)
Реальная **доставка** нового альбома / **multi-account** импорт / **§5 launcher**
в реальном Telegram — требуют сессии владельца / второго аккаунта; в сессии
**не выполнялись** (см. [`telegram-integration.md`](./telegram-integration.md)).
