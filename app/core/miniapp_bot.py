"""3.9.0 / FR-10 §5: embedded Mini App launcher bot (opt-in, self-contained).

The tg-video product is a single self-contained bot/parser. When enabled
(``BOT_RUN=1``) tg-video runs its OWN Bot API long-poller. It uses the raw
Telegram Bot API over HTTP (``getUpdates``/``sendMessage``/``deleteMessage``) --
no Telethon user session -- so it never conflicts with the reader user-clients
or with any other service, and it shares no session file.

Flow:
  * ``/start`` (or any first message) -> the bot replies with the Mini App
    button. A user who already holds an active grant sees "откройте mymp4"; an
    unauthenticated / expired user sees a login prompt -- either way the button
    opens the Mini App, whose existing auth gate (checkAuth + authScreen) is
    what actually enforces the password. So the button always works, but an
    unauthenticated user is routed to password entry, never to the app.
  * When the user authenticates successfully in the Mini App (POST
    /api/auth/verify), the auth flow calls :func:`notify_granted` and the bot
    deletes the launcher message it sent, so no stale prompt is left in the
    chat.

Default OFF (``BOT_RUN=0``) -> production behaviour is unchanged and there is
no second poller on the token. Enabling it requires the token to be tg-video's
own (not already being long-polled by another running bot, else Telegram
answers 409 Conflict) -- that is an owner deployment decision.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

log = logging.getLogger("tg-video.miniapp-bot")

# Sent when deleteMessage fails after a password attempt: the plaintext
# password would otherwise linger in the chat against the invite's promise
# that the message is deleted. Best-effort delete stays best-effort — but
# the user is honestly told to remove the message manually.
_DELETE_FAILED_WARN = ("Не удалось удалить сообщение с паролем. "
                       "Пожалуйста, удалите его вручную в этом чате.")

# Telegram public API base (overridable for offline tests -> a fake endpoint).
API_BASE = "https://api.telegram.org"
# Long-poll wait (server holds the request this long with no updates).
POLL_TIMEOUT = 25
# Retry/backoff after a transient error.
RETRY_DELAY = 3.0


class MiniAppBot:
    """A self-contained Bot API launcher.

    Parameters
    ----------
    token:          the bot token (the one that owns the Mini App URL).
    mini_app_url:   the public Mini App URL (the WebAppInfo.url).
    access:         an ``Access`` instance -- used only to phrase the prompt
                    (granted vs. login). Identity/grant is enforced by the app.
    api_base:       Bot API base URL (tests point this at a fake).
    client_factory: optional ``() -> httpx.AsyncClient`` override for tests.
    """

    def __init__(self, *, token: str, mini_app_url: str, access: Any,
                 api_base: str = API_BASE,
                 client_factory=None, poll_timeout: int = POLL_TIMEOUT,
                 retry_delay: float = RETRY_DELAY, lock=None) -> None:
        self._token = token
        self._mini_app_url = mini_app_url
        self._access = access
        self._api_base = api_base.rstrip("/")
        self._client_factory = client_factory
        self._poll_timeout = poll_timeout
        self._retry_delay = retry_delay
        # 3.13.0 T4.2: the SAME db lock the API's @locked wraps auth/verify
        # with — a bot password attempt and a Mini App attempt serialize on
        # the same read-modify-write (no lost lockout increments).
        self._lock = lock
        # user_id -> (chat_id, message_id) of the last prompt/launcher we sent.
        self._launch: dict[int, tuple[int, int]] = {}
        # user_ids whose launcher message must be deleted (drained by the loop).
        self._pending_delete: set[int] = set()
        self._stop = asyncio.Event()
        self._running = False

    # -- public control ----------------------------------------------------
    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._running

    def notify_granted(self, user_id: int) -> None:
        """Sync, thread-safe (called from the sync auth endpoint). Marks the
        user's launcher message for deletion; the loop performs the API call."""
        self._pending_delete.add(user_id)

    def _api(self, method: str) -> str:
        return f"{self._api_base}/bot{self._token}/{method}"

    def _launcher_markup(self) -> dict:
        return {"inline_keyboard": [[{
            "text": "Открыть mymp4",
            "web_app": {"url": self._mini_app_url},
        }]]}

    async def _delete_message(self, chat_id: int, mid: int) -> bool:
        """Best-effort deleteMessage: the password text must not remain in
        the chat, but a delete failure is an honest warning, not a crash."""
        try:
            async with self._client() as client:
                r = await client.post(self._api("deleteMessage"),
                                      json={"chat_id": chat_id,
                                            "message_id": mid}, timeout=15)
                data = r.json()
            if data.get("ok"):
                return True
            log.warning("miniapp bot: deleteMessage not ok chat=%s msg=%s: %s",
                        chat_id, mid, data.get("description"))
        except Exception:
            log.warning("miniapp bot: deleteMessage failed chat=%s msg=%s",
                        chat_id, mid, exc_info=True)
        return False

    async def _send(self, chat_id: int, user_id: int, text: str,
                    markup: dict | None) -> None:
        payload: dict = {"chat_id": chat_id, "text": text}
        if markup:
            payload["reply_markup"] = markup
        try:
            async with self._client() as client:
                r = await client.post(self._api("sendMessage"), json=payload,
                                      timeout=15)
                r.raise_for_status()
                data = r.json()
        except Exception:
            log.warning("miniapp bot: sendMessage failed for user %s", user_id,
                        exc_info=True)
            return
        if data.get("ok"):
            mid = int(data["result"]["message_id"])
            prev = self._launch.get(user_id)
            self._launch[user_id] = (int(chat_id), mid)
            if prev and prev[1] != mid:
                # superseded prompt/launcher: delete it so the chat stays clean
                await self._delete_message(prev[0], prev[1])
        else:
            log.warning("miniapp bot sendMessage not ok for user %s: %s",
                        user_id, data.get("description"))

    # -- main loop ---------------------------------------------------------
    async def run(self) -> None:
        """Run until :meth:`stop` is called (or the task is cancelled)."""
        self._running = True
        log.info("miniapp launcher bot starting (url=%s)", self._mini_app_url)
        try:
            while not self._stop.is_set():
                # Drain any launcher-message deletions requested while the user
                # was authenticating (sync endpoint -> this async loop).
                await self._drain_deletions()
                try:
                    async for update in self._poll_batch():
                        self._last_update_id = update["update_id"]
                        await self._handle(update)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("miniapp bot: transient error; retrying in %.0fs",
                                  self._retry_delay)
                    await asyncio.sleep(self._retry_delay)
        finally:
            self._running = False
            log.info("miniapp launcher bot stopped")

    async def _poll_batch(self):
        """Yield the updates from one getUpdates call (long-poll)."""
        params = {"timeout": self._poll_timeout, "allowed_updates": "message"}
        if getattr(self, "_last_update_id", None) is not None:
            params["offset"] = self._last_update_id + 1
        async with self._client() as client:
            r = await client.post(self._api("getUpdates"),
                                  json=params, timeout=self._poll_timeout + 10)
            r.raise_for_status()
            data = r.json()
        if not data.get("ok"):
            # 409 Conflict (token polled elsewhere) -> back off loudly but do
            # not spin; log once per burst.
            code = data.get("error_code")
            log.warning("miniapp bot getUpdates not ok: code=%s desc=%s",
                        code, data.get("description"))
            if code == 409:
                await asyncio.sleep(max(self._retry_delay * 4, 20))
            return
        for u in data.get("result", []):
            yield u

    def _client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient()

    # -- handlers ----------------------------------------------------------
    async def _handle(self, update: dict) -> None:
        msg = update.get("message") or {}
        if not msg:
            return
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        chat_id = chat.get("id")
        user_id = sender.get("id")
        text = (msg.get("text") or "").strip()
        if chat_id is None or user_id is None or not text:
            return
        try:
            # INVARIANT (read safety without db_lock): this grant check runs
            # on the event loop thread with NO lock, while verify() runs on
            # to_thread workers UNDER db_lock. That is safe ONLY because the
            # production DB wrapper is ThreadLocalConnection (one connection
            # per thread, WAL file locking); a shared raw connection here
            # would corrupt concurrently (the sqlite3.InterfaceError class —
            # see the regression test in tests/test_miniapp_bot.py).
            granted = bool(self._access.is_access_granted(user_id))
        except Exception:  # never let a grant-check error kill the loop
            log.exception("miniapp bot: grant check failed for user %s", user_id)
            granted = False
        is_start = text == "/start" or text.startswith("/start@")
        if is_start:
            if granted:
                await self._send(int(chat_id), int(user_id), "Откройте mymp4.",
                                 self._launcher_markup())
            else:
                # 3.13.0 T4.1 (FR-10): NO button before authentication — the
                # password is entered as a plain message in this chat.
                await self._send(int(chat_id), int(user_id),
                                 ("Войдите в mymp4. Введите пароль сообщением в "
                                  "этот чат. Сообщение с паролем будет удалено."),
                                 None)
            return
        if chat.get("type") == "private" and not granted:
            # 3.13.0 T4.2 (FR-10): password attempt by chat message.
            await self._handle_password_attempt(int(chat_id), int(user_id),
                                                msg.get("message_id"), text)
        # Groups/channels and granted users' text: ignored by design.

    async def _handle_password_attempt(self, chat_id: int, user_id: int,
                                       msg_id, password: str) -> None:
        def _verify():
            # Same serialization as the API's @locked auth/verify.
            if self._lock is not None:
                with self._lock:
                    return self._access.verify(user_id, password)
            return self._access.verify(user_id, password)

        try:
            res = await asyncio.to_thread(_verify)
        except Exception:
            log.exception("miniapp bot: password verify failed for user %s",
                          user_id)
            # HONEST FAILURE STATE: a server-side error must not be shown as
            # a wrong password (no false lockout pressure on the user, real
            # problem visible in logs). Still fail closed: no grant, and the
            # password message is deleted like on any attempt.
            res = {"ok": False, "status": "server_error", "remaining": 0,
                   "expires_at": None}
        if res.get("ok"):
            # Success: the password message is deleted best-effort, then the
            # Mini App launcher with the button is sent. If the delete FAILED,
            # tell the user to remove it manually (FR-10 promise).
            if msg_id:
                deleted = await self._delete_message(chat_id, int(msg_id))
                if not deleted:
                    await self._send(int(chat_id), int(user_id),
                                     _DELETE_FAILED_WARN, None)
            await self._send(chat_id, user_id, "Откройте mymp4.",
                             self._launcher_markup())
            log.info("miniapp bot: password accepted for user %s", user_id)
            return
        if res.get("status") == "locked":
            body = ("Слишком много неверных попыток. Повторная попытка через "
                    + _fmt_dur(int(res.get("remaining") or 0)) + ".")
        elif res.get("status") == "not_authorized":
            body = "Доступ не выдан. Обратитесь к владельцу mymp4."
        elif res.get("status") == "server_error":
            body = ("Не удалось проверить пароль прямо сейчас. "
                    "Попробуйте немного позже.")
        else:  # "invalid" — wrong password (or none configured)
            rem = int(res.get("remaining") or 0)
            body = ("Неверный пароль." if rem <= 0
                    else "Неверный пароль. Повторная попытка через "
                    + _fmt_dur(rem) + ".")
        if msg_id:
            # The password must not linger in the chat even on failure; if
            # the delete fails, append the manual-removal warning to the reply.
            deleted = await self._delete_message(chat_id, int(msg_id))
            if not deleted:
                body += " " + _DELETE_FAILED_WARN
        try:
            async with self._client() as client:
                await client.post(self._api("sendMessage"),
                                  json={"chat_id": chat_id, "text": body},
                                  timeout=15)
        except Exception:
            log.warning("miniapp bot: failure notice send failed for user %s",
                        user_id, exc_info=True)

    async def _drain_deletions(self) -> None:
        while self._pending_delete:
            user_id = self._pending_delete.pop()
            launch = self._launch.pop(user_id, None)
            if launch is None:
                continue
            chat_id, mid = launch
            if await self._delete_message(chat_id, mid):
                log.info("miniapp bot: launcher message deleted for user %s",
                         user_id)


# -- module-level singleton: the sync auth endpoint calls notify_granted() --
_bot: MiniAppBot | None = None


def _fmt_dur(secs: int) -> str:
    """Human-friendly lockout duration for the chat message."""
    if secs <= 0:
        return "немного"
    if secs < 3600:
        m = max(1, secs // 60)
        return "1 мин" if m == 1 else f"{m} мин"
    if secs < 86400:
        h = secs // 3600
        return "1 час" if h == 1 else f"{h} ч"
    d = secs // 86400
    return "1 день" if d == 1 else f"{d} дн."


def get_bot() -> MiniAppBot | None:
    return _bot


def set_bot(instance: MiniAppBot) -> MiniAppBot:
    """Register the singleton so the sync auth endpoint's notify_granted() and
    stop_bot() reach this instance. The caller OWNS the run task (so app.py can
    cancel it cleanly on shutdown, like its other tasks)."""
    global _bot
    _bot = instance
    return instance


def notify_granted(user_id: int) -> None:
    """No-op-safe hook the auth flow calls after a successful verify. Deletes
    the launcher message for that user when the bot is running."""
    if _bot is not None:
        _bot.notify_granted(user_id)


def stop_bot() -> None:
    global _bot
    if _bot is not None:
        _bot.stop()


def reset_for_tests() -> None:
    """Tests: drop the singleton so start_bot can be exercised again."""
    global _bot
    _bot = None
