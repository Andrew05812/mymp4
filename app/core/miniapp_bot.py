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
                 retry_delay: float = RETRY_DELAY) -> None:
        self._token = token
        self._mini_app_url = mini_app_url
        self._access = access
        self._api_base = api_base.rstrip("/")
        self._client_factory = client_factory
        self._poll_timeout = poll_timeout
        self._retry_delay = retry_delay
        # user_id -> (chat_id, message_id) of the launcher message we sent.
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
        if chat_id is None or user_id is None:
            return
        # /start (optionally /start@Botname), or a bare first message.
        if not (text == "/start" or text.startswith("/start@")):
            return
        try:
            granted = bool(self._access.is_access_granted(user_id))
        except Exception:  # never let a grant-check error kill the loop
            log.exception("miniapp bot: grant check failed for user %s", user_id)
            granted = False
        body = ("Откройте mymp4." if granted
                else "Войдите в mymp4: нажмите кнопку и введите пароль.")
        reply_markup = {"inline_keyboard": [[{
            "text": "Открыть mymp4",
            "web_app": {"url": self._mini_app_url},
        }]]}
        async with self._client() as client:
            r = await client.post(self._api("sendMessage"), json={
                "chat_id": chat_id, "text": body, "reply_markup": reply_markup,
            }, timeout=15)
            r.raise_for_status()
            data = r.json()
        if data.get("ok"):
            mid = data["result"]["message_id"]
            self._launch[user_id] = (int(chat_id), int(mid))
            log.info("miniapp bot: launcher sent to user %s (granted=%s)",
                     user_id, granted)
        else:
            log.warning("miniapp bot sendMessage not ok for user %s: %s",
                        user_id, data.get("description"))

    async def _drain_deletions(self) -> None:
        while self._pending_delete:
            user_id = self._pending_delete.pop()
            launch = self._launch.pop(user_id, None)
            if launch is None:
                continue
            chat_id, mid = launch
            try:
                async with self._client() as client:
                    await client.post(self._api("deleteMessage"),
                                      json={"chat_id": chat_id,
                                            "message_id": mid}, timeout=15)
                log.info("miniapp bot: launcher message deleted for user %s",
                         user_id)
            except Exception:
                log.warning("miniapp bot: failed to delete launcher for user %s",
                            user_id, exc_info=True)


# -- module-level singleton: the sync auth endpoint calls notify_granted() --
_bot: MiniAppBot | None = None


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
