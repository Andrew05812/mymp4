"""3.15.9: private sources open from the SOURCES tab (owner defect).

Owner: «не кликабельны приватные каналы именно во вкладке источники
(при нажатии на источник — в сам источник не переходит)». channel_link
now builds the member-only t.me/c/<internal> form for private
channels/groups, and GET /api/state carries open_link for EVERY row.
"""
import time
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app.core.links import channel_link

BOT = "TEST:BOT"
OWNER = 123


# ------------------------------------------------------------- channel_link
def test_channel_link_public_wins():
    assert channel_link("@chan", -1001234567890).url == "https://t.me/chan"
    assert channel_link("chan").url == "https://t.me/chan"


def test_channel_link_private_supergroup_opens_for_members():
    # -100 prefix stripped BY SHAPE (3.15.3/3.15.4 lesson): the member-only
    # t.me/c/<internal> form must be produced for REAL channel ids.
    lk = channel_link(None, -1002123508241)
    assert lk.url == "https://t.me/c/2123508241"
    assert "members" in (lk.reason or "")


def test_channel_link_no_handle_no_link():
    assert channel_link(None, -1).url is None
    assert channel_link(None, None).url is None
    assert channel_link(None, "").url is None
    # degenerate/short test ids never produce a link
    assert channel_link(None, -123).url is None


def test_channel_link_legacy_basic_group_opens_for_members():
    # 3.15.10 (owner: «именно в этой вкладке» — приватные остались):
    # prod holds 4 LEGACY basic groups with short negative ids
    # (-5368194084 …). Telegram's own copy-link for private chats is
    # t.me/c/<internal id>; for basic groups the internal id is the bare
    # number (no -100 prefix to strip), so members get a link too.
    lk = channel_link(None, -5368194084)
    assert lk.url == "https://t.me/c/5368194084"
    assert "members" in (lk.reason or "")


# ------------------------------------------------------------ API state test
def _init_data(uid: int | None = None) -> str:
    import hashlib
    import hmac
    import json

    data = {"user": json.dumps({"id": OWNER if uid is None else uid,
                                "first_name": "T"}),
            "auth_date": str(int(time.time()))}
    secret = hmac.new(b"WebAppData", BOT.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def H(uid: int | None = None) -> dict:
    return {"X-Init-Data": _init_data(uid)}


def test_state_carries_open_link_for_private_source(tmp_path):
    from app.api import build_app
    from app.core import auth as authmod
    from app.core import db as dbmod
    from app.core import events as evmod
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue
    from app.core.sources import Source, SourceKind

    class _Cache:
        def is_stale(self):
            return False

        def get(self):
            return [Source(id=-1002123508241, title="Щавель приватный",
                           kind=SourceKind.CHANNEL, username=None)]

    import sqlite3

    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"),
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = dbmod.Database(conn)
    el = evmod.EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-test")
    posts = PostStore(conn)
    access = Access(conn)

    class _TG:
        def is_connected(self):
            return True

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db,
                    auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=_TG(), events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False,
                    source_cache=_Cache())
    with TestClient(app) as c:
        d = c.get("/api/state", headers=H()).json()
    conn.close()
    items = {it["id"]: it for it in d["sources"]}
    assert -1002123508241 in items, "private source must be listed"
    it = items[-1002123508241]
    assert it["open_link"] == "https://t.me/c/2123508241"
