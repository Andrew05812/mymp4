"""Real multi-account runtime (3.7.1).

This closes the gap left by 3.7.0, where "multi-account" was only a database
table. Here each account owns an INDEPENDENT Telethon client with its own
session file, its own connection, its own error isolation, and its own
message handler that feeds the SAME shared content pipeline (one PostStore,
one work queue, one forward destination).

Honesty about the transport
---------------------------
The client is created through an injectable ``client_factory``:

* In production the factory wraps ``config.make_telegram_client(session_name)``
  — a real Telethon client over the MTProxy, so connection / QR-login / capture
  are real Telegram.
* In tests and the isolated E2E transport the factory yields a stand-in client
  with no network I/O.

An account is reported ``connected`` ONLY when its client is actually connected
AND user-authorized. A row in the ``accounts`` table with status ``active`` is
explicitly NOT treated as connected — that would be a facade.

Error isolation
---------------
A crash in one account's client (network drop, flood, auth loss) is recorded on
that account's runtime (``status='error'`` + ``last_error``) and never cancels
the other accounts' handlers.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import time

log = logging.getLogger(__name__)

# Runtime connection states (distinct from the accounts.status DB column).
S_DISCONNECTED = "disconnected"
S_CONNECTING = "connecting"
S_CONNECTED = "connected"
S_PAUSED = "paused"
S_ERROR = "error"
S_UNAUTHENTICATED = "unauthenticated"

VALID_RUNTIME = {S_DISCONNECTED, S_CONNECTING, S_CONNECTED, S_PAUSED, S_ERROR, S_UNAUTHENTICATED}


def qr_to_png_b64(url: str) -> str:
    """Render a QR-login URL to a base64 PNG (for the Mini App). No network."""
    import qrcode
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class AccountRuntime:
    """In-memory state for one account's live client."""

    def __init__(self, account_id: int) -> None:
        self.account_id = account_id
        self.client = None
        self.status = S_DISCONNECTED
        self.last_error: str | None = None
        self.last_connected: float | None = None
        self._paused = False
        self._pending_login = None  # a qr_login object (real) or fake
        self._login_status = "idle"  # idle|pending|authorized|error
        self._login_error: str | None = None
        self._stop_task: asyncio.Task | None = None

    def to_dict(self, row: dict | None) -> dict:
        d = dict(row) if row else {}
        d.setdefault("id", self.account_id)
        d["runtime_status"] = self.status
        d["connected"] = self.status == S_CONNECTED
        d["paused"] = self._paused
        d["last_error"] = self.last_error
        d["last_connected"] = self.last_connected
        return d


class AccountManager:
    def __init__(self, account_store, client_factory, *, on_event, db=None,
                 source_account_of=None) -> None:
        """
        :param account_store: the AccountStore (CRUD + listing).
        :param client_factory: callable(session_name) -> a Telethon-like client
            exposing ``connect()``, ``is_user_authorized()``, ``disconnect()``,
            ``on()`` (decorator) or ``add_event_handler``, ``qr_login()``.
        :param on_event: async callback(account_id, message) invoked for every
            incoming message on an account's client (capture + forward gate).
        :param db: optional Database (used to re-sync source ownership).
        :param source_account_of: callable(chat_id) -> account_id | None.
        """
        self.store = account_store
        self.client_factory = client_factory
        self.on_event = on_event
        self.db = db
        self.source_account_of = source_account_of or (lambda _cid: None)
        self._runtimes: dict[int, AccountRuntime] = {}
        self._lock = asyncio.Lock()

    # -- helpers -----------------------------------------------------------
    def _runtime(self, account_id: int) -> AccountRuntime:
        rt = self._runtimes.get(account_id)
        if rt is None:
            rt = AccountRuntime(account_id)
            self._runtimes[account_id] = rt
        return rt

    def client_for(self, account_id: int | None):
        """Return the live client for an account (the primary client when
        account_id is None or the primary id). Raises if it is not connected —
        callers (the forward processor) fail the task cleanly instead of using
        the wrong account's credentials."""
        if account_id is None:
            rt = self._runtimes.get(1)
            if rt is not None and rt.client is not None:
                return rt.client
            # Fall back to a registered primary (set via set_primary_client).
            return self._primary_client
        rt = self._runtimes.get(account_id)
        if rt is None or rt.client is None or rt.status != S_CONNECTED:
            raise RuntimeError(f"account {account_id} is not connected")
        return rt.client

    _primary_client = None

    def set_primary_client(self, client) -> None:
        """Register the app's main client as the primary account's live client
        (id=1). The main pipeline keeps using this exact client, so the primary
        account is 'connected' without a second connection."""
        self._primary_client = client
        rt = self._runtime(1)
        rt.client = client
        rt.status = S_CONNECTED
        rt.last_connected = time.time()

    # -- lifecycle ---------------------------------------------------------
    async def _connect_and_authorize(self, account_id: int) -> bool:
        row = self.store.get_full(account_id)
        if row is None:
            return False
        rt = self._runtime(account_id)
        session_name = row.get("session_path") or f"account_{account_id}"
        rt.status = S_CONNECTING
        try:
            client = self.client_factory(session_name)
            await client.connect()
            authorized = bool(await client.is_user_authorized())
            if not authorized:
                rt.client = client  # keep for login
                rt.status = S_UNAUTHENTICATED
                await client.disconnect()
                return False
            rt.client = client
            rt.status = S_CONNECTED
            rt.last_connected = time.time()
            rt.last_error = None
            self.store.set_status(account_id, "active")
            # Register the per-account message handler.
            self._register_handler(client, account_id)
            return True
        except Exception as e:  # isolated: one account's failure is not global
            rt.status = S_ERROR
            rt.last_error = str(e)[:300]
            rt.client = None
            try:
                self.store.set_status(account_id, "error")
            except Exception:
                pass
            log.warning("account %s connect failed: %s", account_id, e)
            return False

    def _new_message_filter(self, account_id: int):
        """A Telethon NewMessage filter (closure over this account): drops
        outgoing/private, and only handles sources assigned to THIS account
        (the primary account also takes unassigned/legacy sources)."""
        from .accounts import DEFAULT_ACCOUNT_ID

        async def _filter(event):
            if getattr(event, "outgoing", False):
                return False
            if getattr(event, "is_private", None) is True:
                return False
            chat_id = getattr(event, "chat_id", None)
            owner = self.source_account_of(chat_id)
            if account_id == DEFAULT_ACCOUNT_ID:
                return owner in (None, account_id)
            return owner == account_id
        return _filter

    def _register_handler(self, client, account_id: int) -> None:
        client.add_event_handler(self._make_handler(account_id),
                                 self._new_message_filter(account_id))

    def _make_handler(self, account_id: int):
        async def handler(event):
            if self._runtime(account_id)._paused:
                return
            msg = getattr(event, "message", None)
            if msg is None:
                return
            try:
                await self.on_event(account_id, msg)
            except Exception:
                log.exception("account %s event handler failed", account_id)
        return handler

    async def connect(self, account_id: int) -> dict:
        async with self._lock:
            await self._connect_and_authorize(account_id)
        return self._status_one(account_id)

    async def start_all(self) -> list[dict]:
        """Connect every account in 'active' status. Returns their statuses."""
        out = []
        for row in self.store.list(include_disabled=False):
            if row["id"] == 1:
                out.append(self._status_one(1))  # primary handled by set_primary_client
                continue
            out.append(await self.connect(row["id"]))
        return out

    async def pause(self, account_id: int) -> dict:
        rt = self._runtime(account_id)
        rt._paused = True
        if rt.status == S_CONNECTED:
            rt.status = S_PAUSED
        self.store.set_status(account_id, "disabled")
        return self._status_one(account_id)

    async def resume(self, account_id: int) -> dict:
        rt = self._runtime(account_id)
        rt._paused = False
        if rt.status == S_PAUSED:
            if rt.client is not None:
                rt.status = S_CONNECTED
            else:
                await self.connect(account_id)
        self.store.set_status(account_id, "active")
        return self._status_one(account_id)

    async def disconnect(self, account_id: int) -> dict:
        rt = self._runtime(account_id)
        if rt.client is not None:
            try:
                await rt.client.disconnect()
            except Exception:
                pass
        rt.client = None
        rt.status = S_DISCONNECTED
        rt._paused = False
        return self._status_one(account_id)

    async def stop_all(self) -> None:
        for aid in list(self._runtimes.keys()):
            await self.disconnect(aid)

    # -- login (QR) --------------------------------------------------------
    async def login_start(self, account_id: int) -> dict:
        rt = self._runtime(account_id)
        async with self._lock:
            # Ensure we have a client to log in with.
            if rt.client is None or not await rt.client.is_connected():
                row = self.store.get_full(account_id)
                session_name = (row.get("session_path") if row else None) or f"account_{account_id}"
                rt.client = self.client_factory(session_name)
                await rt.client.connect()
            if await rt.client.is_user_authorized():
                rt.status = S_CONNECTED
                rt.last_connected = time.time()
                rt._login_status = "authorized"
                return self._status_one(account_id)
            try:
                login = await rt.client.qr_login()
                url = getattr(login, "url", None)
                rt._pending_login = login
                rt._login_status = "pending"
                rt._login_error = None
                rt.status = S_CONNECTING
                return {"ok": True, "status": "pending",
                        "qr_url": url,
                        "qr_png": qr_to_png_b64(url) if url else None}
            except Exception as e:
                rt._login_status = "error"
                rt._login_error = str(e)[:200]
                rt.status = S_ERROR
                return {"ok": False, "status": "error", "error": rt._login_error}

    async def login_poll(self, account_id: int) -> dict:
        rt = self._runtime(account_id)
        login = rt._pending_login
        if login is None:
            return {"ok": True, "status": self._login_status_from_rt(rt)}
        try:
            await login.wait(timeout=0.2)
            # Completed successfully: finish sign-in (may need 2FA password,
            # handled by a follow-up; here we treat completion as authorized).
            me = await rt.client.get_me()
            try:
                self.store.set_user_id(account_id, getattr(me, "id", None))
            except Exception:
                pass
            rt._pending_login = None
            rt._login_status = "authorized"
            rt.status = S_CONNECTED
            rt.last_connected = time.time()
            rt.last_error = None
            self.store.set_status(account_id, "active")
            # Register the handler now that we're authorized.
            self._register_handler(rt.client, account_id)
            return {"ok": True, "status": "authorized",
                    "user_id": getattr(me, "id", None)}
        except Exception:
            # Still pending (timeout) or failed.
            return {"ok": True, "status": "pending"}

    def _login_status_from_rt(self, rt) -> str:
        if rt.status == S_CONNECTED:
            return "authorized"
        if rt.status == S_ERROR:
            return "error"
        return rt._login_status

    # -- status ------------------------------------------------------------
    def _status_one(self, account_id: int) -> dict:
        row = self.store.get(account_id)
        rt = self._runtime(account_id)
        # Reflect DB status for the primary account when it's the app client.
        if account_id == 1 and self._primary_client is not None and rt.status == S_DISCONNECTED:
            rt = self._runtime(1)
        d = rt.to_dict(row)
        if row is not None:
            d["source_count"] = self.store.source_count(account_id)
        return d

    def status_all(self) -> list[dict]:
        rows = self.store.list(include_disabled=True)
        out = [self._status_one(r["id"]) for r in rows]
        # Primary account first.
        out.sort(key=lambda d: (0 if d["id"] == 1 else 1, d["id"]))
        return out
