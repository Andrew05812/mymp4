"""A minimal stand-in Telethon client for the REAL startup/shutdown test.

The startup test runs the actual production entrypoint (``app.py``) end-to-end,
but through an isolated data dir (``MYMP4_DATA_DIR``) and this client (via
``MYMP4_TELEGRAM_CLIENT_FACTORY``). It performs NO network I/O — it stands in
for the documented transport boundary, exactly like the E2E fixture's
``FakeClient``. Its job is to let ``app.py``'s real init order, uvicorn server,
AccountManager and shutdown path run for real.
"""
from __future__ import annotations

import asyncio
import os


class _Me:
    id = 777000
    username = "qa_startup_account"


class _Entity:
    def __init__(self, id_):
        self.id = id_
        self.title = f"Channel {id_}"
        self.username = None
        self.broadcast = True
        self.megagroup = False
        self.participants_count = 0


class _Msg:
    def __init__(self, mid):
        self.id = mid
        self.media = None
        self.text = ""
        self.chat_id = 0
        self.grouped_id = None


class _Qr:
    url = "https://qr.telegram.example/startup-fake"

    async def wait(self, timeout=None):
        # Never completes in the startup test (no real login round-trip).
        await asyncio.sleep(3600)


# Module-level registry of every fake client created in this process (module
# scope, not a mutable class attribute, so ruff RUF012 is satisfied).
_FAKE_INSTANCES: list[StartupFakeClient] = []


class StartupFakeClient:
    """Client created per session_name; supports the full app.py lifecycle."""

    def __init__(self, session_name: str = "session"):
        self.session_name = session_name
        self._connected = False
        self._handlers: list = []
        self._run_event = asyncio.Event()
        self._sent: list = []
        self._auto_disconnect_after = float(
            os.environ.get("QA_FAKE_TELEGRAM_DISCONNECT_AFTER", "0") or 0)
        # 3.10.1 closeout (degraded-startup test): the first N connect() calls
        # fail with a network error (simulating a degraded DC route); the next
        # one succeeds after CONNECT_DELAY seconds.
        self._connect_fails = int(
            os.environ.get("QA_FAKE_TELEGRAM_CONNECT_FAILS", "0") or 0)
        self._connect_delay = float(
            os.environ.get("QA_FAKE_TELEGRAM_CONNECT_DELAY", "0") or 0)
        _FAKE_INSTANCES.append(self)

    # -- lifecycle ---------------------------------------------------------
    def on(self, event=None):
        def decorator(fn):
            self._handlers.append((event, fn))
            return fn
        return decorator

    def add_event_handler(self, handler, filter):
        self._handlers.append((filter, handler))

    async def connect(self):
        if self._connect_delay > 0:
            await asyncio.sleep(self._connect_delay)
        if self._connect_fails > 0:
            self._connect_fails -= 1
            raise ConnectionError("simulated network outage (QA)")
        self._connected = True
        if self._auto_disconnect_after > 0:
            # Simulate a later Telegram disconnect (a real scenario); triggers
            # the entrypoint's shutdown path on a clean, platform-independent
            # signal instead of a Windows console CTRL_BREAK.
            try:
                loop = asyncio.get_running_loop()
                loop.call_later(self._auto_disconnect_after,
                                lambda: asyncio.ensure_future(self.disconnect()))
            except RuntimeError:
                pass

    def is_connected(self):
        return self._connected

    async def is_user_authorized(self):
        return True

    async def get_me(self):
        return _Me()

    async def disconnect(self):
        self._connected = False
        self._run_event.set()

    async def run_until_disconnected(self):
        # Blocks until disconnect() (or the task is cancelled on shutdown).
        await self._run_event.wait()

    async def qr_login(self):
        return _Qr()

    # -- API surface (so build_app / ops can run) -------------------------
    async def get_entity(self, ref):
        try:
            n = int(ref)
        except (ValueError, TypeError):
            n = 1
        return _Entity(n)

    async def get_message(self, chat, msg_id):
        return _Msg(msg_id)

    async def get_messages(self, chat, ids=None, limit=None):
        return [_Msg(i) for i in (list(ids) if ids else [])]

    async def send_file(self, chat, media, *, caption, reply_to=None):
        self._sent.append(("file", caption))

        class _R:
            id = 900000 + len(self._sent)
        return _R()

    async def send_message(self, chat, text, **kw):
        self._sent.append(("message", text))

        class _R:
            id = 910000 + len(self._sent)
        return _R()

    async def forward_messages(self, dest, msgs, from_peer=None):
        self._sent.append(("forward", len(msgs)))
        return list(msgs)

    async def iter_dialogs(self, limit=None):
        """Yield a couple of source dialogs (a channel + a group) so the real
        app's ``enumerate_sources`` populates the catalog (both users then see
        the SAME shared source list)."""
        def _mk(id_, title, username, channel):
            ent = type("Ent", (), {})()
            ent.id = id_
            ent.title = title
            ent.username = username
            ent.broadcast = channel
            ent.megagroup = (not channel)
            ent.participants_count = 100
            d = type("D", (), {})()
            d.id = id_
            d.name = title
            d.is_user = False
            d.is_channel = channel
            d.is_group = (not channel)
            d.entity = ent
            return d
        for id_, title, username, channel in ((4001, "QA Канал A", "qa_chan_a", True),
                                              (4002, "QA Группа B", "qa_grp_b", False)):
            yield _mk(id_, title, username, channel)

    async def download_media(self, file_id, file=None, **kw):
        if file:
            with open(file, "wb") as fh:
                fh.write(b"\x89PNG\r\n\x1a\nFAKE")
        return file


def make_fake_client(session_name: str = "session") -> StartupFakeClient:
    return StartupFakeClient(session_name)
