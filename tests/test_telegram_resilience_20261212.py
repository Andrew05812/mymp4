"""2026-12-12 — HTTP-resilience regression tests (degraded-startup closeout).

Incident: the local Telegram WS-proxy could not reach DC2 and closed every
client connection; ``app.py`` then blocked the HTTP port on ``client.connect()``
and the whole Mini App / queue UI / monitoring was down (Tailscale Funnel 502)
even though the web server itself had nothing to do with Telegram.

The entrypoint now starts the API in DEGRADED mode after ``TG_CONNECT_TIMEOUT``
and keeps reconnecting in the background (``_telegram_lifecycle``). These tests
cover the owner's checklist against the REAL entrypoint (subprocess, QA fake
client) plus the in-process media path:

  1. Telegram unreachable at startup      -> HTTP comes up anyway (degraded),
     honest ``telegram_connected=false``;
  2. Telegram returns later               -> the SAME process connects without
     restarting the web server (exactly one uvicorn start, bounded retries,
     no runaway tasks);
  3. connection lost AFTER startup        -> the web server stays available,
     healthz flips false -> truthfully, recovery needs no restart
     (a transient drop must NOT end ``run_until_disconnected``);
  4. SIGTERM while degraded               -> clean shutdown of the background
     reconnect task (no leaked pending tasks, exit 0);
  5. fatal session error (revoked key)    -> exit instead of retrying forever;
  6. media API while the session is down  -> honest 502 quickly (never a
     hang), 200 with real bytes after recovery; media_cache maps the
     ConnectionError of a disconnected client to DownloadFailed.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_media_stream_20261211 import (
    BOT,
    MP4,
    OWNER,
    TICKET_KEY,
    FakeMediaClient,
    H,
    _seed,
)
from test_startup_shutdown import (
    _drain_then_wait,
    _env,
    _get,
    _wait_health,
)


def _start(data: Path, port: int, extra: dict, log_path: Path):
    logf = open(str(log_path), "w", encoding="utf-8")  # noqa: SIM115  # child writes to this fd
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data, port, extra),
                         cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT)
    return p, logf


def _tg_flag(base):
    """Live telegram_connected flag from healthz (None when not reachable)."""
    code, body = _get(base, "/healthz")
    if code != 200:
        return None
    try:
        return json.loads(body).get("telegram_connected")
    except ValueError:
        return None


def _poll(predicate, timeout_s, interval=0.3):
    """First truthy predicate() result within the deadline, else None."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        v = predicate()
        if v:
            return v
        time.sleep(interval)
    return None


# ------------------------------------------------------- degraded startup (t1)
def test_repeated_connect_failures_degraded_then_recover(tmp_path):
    """The first 6 connect() attempts fail. HTTP must come up anyway (degraded
    mode, honest telegram_connected=false), retry with a controlled delay and
    recover in the SAME process -- exactly one uvicorn start, bounded attempts,
    no traceback."""
    data = tmp_path / "res-t1"; data.mkdir()
    base = "http://127.0.0.1:8111"
    log_path = tmp_path / "t1.log"
    p, logf = _start(data, 8111, {
        "QA_FAKE_TELEGRAM_CONNECT_FAILS": "6",
        "TG_RECONNECT_DELAY": "1.0",
        "TG_CONNECT_TIMEOUT": "20",
    }, log_path)
    try:
        assert _wait_health(base, tries=60), \
            "HTTP did not come up while Telegram was unreachable"
        assert _tg_flag(base) is False, \
            "healthz must honestly report telegram_connected=false in degraded mode"
        assert _poll(lambda: _tg_flag(base) is True, timeout_s=25), \
            "Telegram client never recovered after the simulated outage"
        assert p.poll() is None, "process died during the failure window"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
        logf.close()
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    assert "degraded mode" in log_text, log_text[-500:]
    assert "Telegram user session authorized (user_id=777000)" in log_text, \
        log_text[-500:]
    # Bounded retries: 6 failures + 1 success = 7 attempts, ONE HTTP start.
    assert log_text.count("[qa-fake] connect attempt #") == 7, log_text[-800:]
    assert log_text.count("Started server process") == 1, \
        "web server was restarted while Telegram was down"
    assert "Traceback" not in log_text, log_text[-800:]


# ------------------------------------------------- mid-run transient drop (t2)
def test_mid_run_transient_drop_keeps_http_and_recovers(tmp_path):
    """A transient Telegram connection loss AFTER startup must not take the web
    server down: healthz flips false -> true honestly, the process keeps
    serving, and run_until_disconnected() is NOT ended by a transient drop
    (only a real shutdown ends it)."""
    data = tmp_path / "res-t2"; data.mkdir()
    base = "http://127.0.0.1:8112"
    log_path = tmp_path / "t2.log"
    p, logf = _start(data, 8112, {
        "QA_FAKE_TELEGRAM_DROP_AT": "3",   # drop 3s after a successful connect
        "QA_FAKE_TELEGRAM_DROP_FOR": "6",  # auto-recover after 6s
        "TG_CONNECT_TIMEOUT": "20",
    }, log_path)
    try:
        assert _wait_health(base, tries=60), "app not healthy before the drop"
        assert _poll(lambda: _tg_flag(base) is True, timeout_s=5), \
            "client never connected before the simulated drop"
        # The transient drop is reflected honestly in healthz...
        assert _poll(lambda: _tg_flag(base) is False, timeout_s=10), \
            "drop not reflected in telegram_connected"
        # ...and the web server keeps serving normally DURING the drop.
        assert _get(base, "/healthz")[0] == 200
        assert _get(base, "/api/state")[0] == 401, \
            "API must stay gated and responsive during the drop"
        assert p.poll() is None, "process died during the transient drop"
        # Recovery without any restart.
        assert _poll(lambda: _tg_flag(base) is True, timeout_s=15), \
            "client never recovered after the transient drop"
        assert p.poll() is None, "process died during recovery"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
        logf.close()
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    assert "transient drop simulated" in log_text, log_text[-500:]
    assert "transient drop recovered" in log_text, log_text[-500:]
    assert log_text.count("Started server process") == 1, \
        "web server was restarted on a transient drop"
    assert "Telethon disconnected unexpectedly" not in log_text, \
        "transient drop ended run_until_disconnected (it must NOT)"


# --------------------------------------------- SIGTERM while degraded (t3/t4)
def test_sigterm_while_degraded_shuts_down_cleanly(tmp_path):
    """SIGTERM in degraded mode (Telegram never comes up) must run the full
    graceful shutdown: cancel the reconnect loop, log the clean-stop markers,
    exit 0 and leak no pending tasks."""
    if os.name != "posix":
        pytest.skip("asyncio add_signal_handler is POSIX-only")
    data = tmp_path / "res-t3"; data.mkdir()
    base = "http://127.0.0.1:8113"
    log_path = tmp_path / "t3.log"
    p, logf = _start(data, 8113, {
        "QA_FAKE_TELEGRAM_CONNECT_FAILS": "1000000",  # never succeeds
        "TG_RECONNECT_DELAY": "30",                   # stay in the retry sleep
        "TG_CONNECT_TIMEOUT": "5",
    }, log_path)
    try:
        assert _wait_health(base, tries=60), "degraded HTTP did not come up"
        code, body = _get(base, "/healthz")
        assert code == 200 and json.loads(body).get("telegram_connected") is False, body
        p.send_signal(signal.SIGTERM)
        rc = _drain_then_wait(p, 25)
    finally:
        if p.poll() is None:
            p.kill()
        logf.close()
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    assert p.returncode is not None, "process did not exit after SIGTERM"
    assert rc == 0, f"expected clean exit 0, got {rc}; tail: {log_text[-400:]!r}"
    assert "stopping cleanly" in log_text, log_text[-400:]
    assert "graceful shutdown complete" in log_text, log_text[-400:]
    assert "Task was destroyed" not in log_text, \
        f"leaked pending tasks at shutdown: {log_text[-600:]!r}"


# ------------------------------------------------- fatal session error (t5)
def test_fatal_session_error_exits_instead_of_retrying_forever(tmp_path):
    """A session-level failure (revoked auth key) must NOT be retried forever:
    the lifecycle re-raises, the process exits for systemd to report a failure,
    and exactly ONE connect attempt is made (no runaway retry loop)."""
    data = tmp_path / "res-t5"; data.mkdir()
    log_path = tmp_path / "t5.log"
    p, logf = _start(data, 8114, {
        "QA_FAKE_TELEGRAM_CONNECT_AUTH_FAIL": "1",
        "TG_RECONNECT_DELAY": "0.2",
        "TG_CONNECT_TIMEOUT": "10",
    }, log_path)
    hung = False
    rc = None
    try:
        rc = p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        hung = True
    finally:
        if p.poll() is None:
            p.kill()
        logf.close()
    assert not hung, "process hung instead of exiting on a fatal session error"
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    assert rc is not None and rc != 0, \
        f"fatal session error must exit non-zero, got {rc}"
    assert "session invalid" in log_text and "exiting for manual re-login" in log_text, \
        log_text[-500:]
    # No retry storm: the fatal error is raised on the first attempt.
    assert log_text.count("[qa-fake] connect attempt #") == 1, log_text[-800:]


# --------------------------------------------- media API vs dead session (t6)
def _make_downable_env(tmp_path):
    """Same wiring as test_media_stream_20261211._make_env, but with a client
    that can flip to a real-Telethon-shaped disconnected state on demand."""
    import sqlite3

    from fastapi.testclient import TestClient

    from app.api import build_app
    from app.core import auth as authmod
    from app.core.db import Database
    from app.core.events import EventLog
    from app.core.password_auth import Access
    from app.core.posts import PostStore
    from app.core.queue import Queue

    class DownableMediaClient(FakeMediaClient):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.down = False

        async def get_messages(self, chat, ids=None, limit=None):
            if self.down:
                # Exactly what real Telethon 1.45 raises on a disconnected
                # client: an immediate ConnectionError, never a hang.
                raise ConnectionError("Cannot send requests while disconnected")
            return await super().get_messages(chat, ids, limit)

    tg = DownableMediaClient(payload=MP4)
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db = Database(conn)
    el = EventLog(conn)
    queue = Queue(conn, eventlog=el, worker_id="w-resilience")
    posts = PostStore(conn)
    access = Access(conn)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    app = build_app(database=db, auth=authmod.TelegramAuth([BOT], OWNER, 3600),
                    tg_client=tg, events=el, queue=queue,
                    post_store=posts, access=access,
                    frame_dir=frames_dir, auth_required=False,
                    media_ticket_key=TICKET_KEY)
    return {"conn": conn, "posts": posts, "tg": tg,
            "client": TestClient(app), "tmp": tmp_path}


def test_media_api_honest_502_while_down_200_after_recovery(tmp_path):
    """APIs that need the Telegram session must answer with a clear
    'unavailable' state instead of hanging: while the session is down the media
    endpoint answers 502 fast; after recovery the same request serves the real
    bytes (200) exactly once."""
    env = _make_downable_env(tmp_path)
    try:
        posts, tg, client = env["posts"], env["tg"], env["client"]
        p = _seed(posts)
        url = f"/api/posts/{p.id}/media?pos=1"

        tg.down = True
        t0 = time.time()
        r = client.get(url, headers=H())
        elapsed = time.time() - t0
        assert r.status_code == 502, \
            f"expected honest 502 while Telegram is down, got {r.status_code}"
        assert elapsed < 10, \
            f"media request hung while Telegram was down ({elapsed:.1f}s)"
        assert not list(tmp_path.glob("**/*.part")), "partial file left behind"

        tg.down = False
        r2 = client.get(url, headers=H())
        assert r2.status_code == 200, r2.text[:200]
        assert r2.content == MP4
        assert tg.downloads == 1, "must download exactly once after recovery"
    finally:
        env["conn"].close()


def test_cache_connection_error_maps_to_download_failed(tmp_path):
    """Unit level: a disconnected client (ConnectionError from get_messages,
    real Telethon behaviour) surfaces as DownloadFailed -> API 502, never as a
    hang or a silent success."""
    from app.core import media_cache

    class DisconnectedClient(FakeMediaClient):
        async def get_messages(self, chat, ids=None, limit=None):
            raise ConnectionError("Cannot send requests while disconnected")

    with pytest.raises(media_cache.DownloadFailed):
        asyncio.run(media_cache.get_or_download(
            DisconnectedClient(), "fid", tmp_path, key="k-down",
            media_type="video", origin_chat=-1000, origin_msg_id=7))
    assert not list(tmp_path.glob("*.part"))


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        for fn in (test_repeated_connect_failures_degraded_then_recover,
                   test_mid_run_transient_drop_keeps_http_and_recovers,
                   test_fatal_session_error_exits_instead_of_retrying_forever,
                   test_media_api_honest_502_while_down_200_after_recovery,
                   test_cache_connection_error_maps_to_download_failed):
            d = Path(td) / fn.__name__
            d.mkdir(parents=True, exist_ok=True)
            fn(d)
            print(f"[ok] {fn.__name__}")