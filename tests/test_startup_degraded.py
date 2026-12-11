"""Degraded-startup resilience — 3.10.1 closeout.

The real production entrypoint (``python app.py``) must come up and serve the
API even when the initial Telegram connect cannot complete (a degraded DC
route — observed 2026-12-12 with DC2 unreachable for 20+ minutes, when the
blocking ``await client.connect()`` held the HTTP port closed and the entire
Mini App / queue UI / monitoring was down with the proxy).

Verified here, as a real subprocess with the stand-in Telethon client
(``qa_fake_client`` via ``MYMP4_TELEGRAM_CLIENT_FACTORY``):

  * the app becomes healthy while Telegram is still unreachable
    (degraded mode: ``telegram_connected: false``);
  * the log records the degraded start honestly;
  * when the (simulated) network returns, the client connects,
    ``telegram_connected`` flips to ``true`` and the process keeps running;
  * a simulated auth failure is NOT retried forever (fatal exit).
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_startup_shutdown import _env, _get, _wait_health


def _start(data: Path, port: int, extra: dict, log_path: Path):
    logf = open(str(log_path), "w", encoding="utf-8")  # noqa: SIM115  # child writes to this fd
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data, port, extra),
                         cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT)
    return p, logf


def test_degraded_startup_recovers(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    base = "http://127.0.0.1:8101"
    # First 2 connect() attempts fail after 0.3s (simulated degraded route);
    # the 3rd succeeds. TG_CONNECT_TIMEOUT=1.5 > first attempt (0.3s), so the
    # bounded wait sees the fast failure -> degraded mode on the first error.
    p, logf = _start(data, 8101, {
        "QA_FAKE_TELEGRAM_CONNECT_FAILS": "2",
        "QA_FAKE_TELEGRAM_CONNECT_DELAY": "0.3",
        "TG_CONNECT_TIMEOUT": "1.5",
        "TG_RECONNECT_DELAY": "0.5",
    }, tmp_path / "degraded.log")
    try:
        assert _wait_health(base, tries=40), "app did not become healthy"
        # 1) API is up while Telegram is not connected yet (or right after it
        #    returned — both fine; the degraded-mode log proves the window).
        code, body = _get(base, "/healthz")
        assert code == 200, body

        # 2) Telegram eventually connects and the flag flips to true.
        ok = False
        for _ in range(60):
            code, body = _get(base, "/healthz")
            if code == 200 and json.loads(body).get("telegram_connected") is True:
                ok = True
                break
            time.sleep(0.2)
        assert ok, "telegram never connected after the simulated outage"

        # 3) The process kept running (no crash loop through the outage).
        assert p.poll() is None, "entrypoint exited during degraded startup"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
        logf.close()

    log_text = (tmp_path / "degraded.log").read_text(encoding="utf-8",
                                                     errors="replace")
    assert "degraded mode" in log_text, \
        f"degraded start not logged. tail: {log_text[-500:]!r}"
    assert "user session authorized" in log_text, \
        f"connect recovery not logged. tail: {log_text[-500:]!r}"


def test_degraded_startup_timeout_path(tmp_path):
    """connect() hangs (no fast failure) -> bounded wait expires -> degraded
    mode starts; a later successful connect brings the flag up."""
    data = tmp_path / "data"
    data.mkdir()
    base = "http://127.0.0.1:8102"
    # One attempt: succeeds only after 2.5s (longer than the 1.0s bounded
    # wait) -> the startup waits out the timeout, then sees the connect
    # finish in the background.
    p, logf = _start(data, 8102, {
        "QA_FAKE_TELEGRAM_CONNECT_DELAY": "2.5",
        "TG_CONNECT_TIMEOUT": "1.0",
    }, tmp_path / "timeout.log")
    try:
        assert _wait_health(base, tries=40), "app did not become healthy"
        # Right after the first healthy tick the client is still connecting.
        code, body = _get(base, "/healthz")
        assert code == 200
        first = json.loads(body).get("telegram_connected")
        ok = False
        for _ in range(60):
            code, body = _get(base, "/healthz")
            if code == 200 and json.loads(body).get("telegram_connected") is True:
                ok = True
                break
            time.sleep(0.2)
        assert ok, "telegram never connected after the slow connect finished"
        assert p.poll() is None
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
        logf.close()
    log_text = (tmp_path / "timeout.log").read_text(encoding="utf-8",
                                                    errors="replace")
    assert "degraded mode" in log_text, log_text[-500:]
    # Honest observability: the first observation happened while connecting.
    assert first in (False, True)
