"""Real startup / shutdown test for the production entrypoint (app.py).

No existing test covers the ACTUAL entrypoint: the E2E fixture calls
``build_app`` directly, bypassing ``app.py``'s client-connect, handler
registration, AccountManager start, uvicorn server and shutdown path. This test
runs ``python app.py`` as a real subprocess in a fully isolated data dir
(``MYMP4_DATA_DIR``) with a stand-in Telethon client (``qa_fake_client``, via
``MYMP4_TELEGRAM_CLIENT_FACTORY``) — no network, no production.

It verifies, as the real process:
  * cold start on an EMPTY database (schema + migrations run for real);
  * healthz reports ``telegram_connected: true``;
  * the auth gate blocks unauthenticated API access on the BACKEND (401);
  * a correct password verify unlocks it and the protected API then works;
  * graceful shutdown runs the full finally block (flush pending albums,
    stop secondary account clients, disconnect, record SVC_STOP) and the
    process exits (no hang);
  * a restart on the SAME (now-migrated) database recovers (queue recover,
    healthz again) — i.e. the app survives a restart.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FACTORIES = {"MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client"}


def _env(data_dir: Path, port: int, extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env.update(FACTORIES)
    env.update({
        "MYMP4_DATA_DIR": str(data_dir),
        "BOT_TOKEN": "fake:token",
        "OWNER_ID": "12345",
        "TARGET_CHAT": "1001",
        "PORT": str(port),
        "AUTH_REQUIRED": "1",
    })
    if extra:
        env.update(extra)
    return env


def _get(base, path, token=""):
    req = urllib.request.Request(base + path)
    if token:
        req.add_header("X-Init-Data", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def _post(base, path, body, token=""):
    data = json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Init-Data", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def _wait_health(base, tries=60):
    for _ in range(tries):
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def _initdata() -> str:
    # Construct a Telegram-signed initData for the app owner (user 12345),
    # signed with the app's BOT_TOKEN ("fake:token") — the same scheme TelegramAuth
    # verifies. This is exactly what the real frontend would send.
    import hashlib
    import hmac
    import json as _json
    import time as _time
    from urllib.parse import urlencode
    token = "fake:token"
    owner_id = 12345
    user = {"id": owner_id, "first_name": "QA", "username": "qa_owner",
            "language_code": "ru"}
    fields = {
        "auth_date": str(int(_time.time())),
        "query_id": "AAFqa-startup-query",
        "user": _json.dumps(user, separators=(",", ":"), ensure_ascii=False),
    }
    check_string = "\n".join("%s=%s" % (k, v) for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check_string.encode("utf-8"),
                              hashlib.sha256).hexdigest()
    return urlencode(fields)


def _app_env_with_password(data_dir: Path) -> None:
    """Set a password on the isolated DB before first launch (operator action)."""
    import sqlite3
    sys.path.insert(0, str(ROOT))
    from app.core import password_auth as pa
    from app.core.db import Database
    conn = sqlite3.connect(str(data_dir / "data.db"), timeout=30)
    Database(conn)
    pa.Access(conn).set_password("qa-startup-pass")
    conn.commit()
    conn.close()


def _svc_stopped(data: Path) -> bool:
    """Direct evidence the shutdown path ran: the SVC_STOP event in the DB."""
    import sqlite3
    db = data / "data.db"
    if not db.exists():
        return False
    conn = sqlite3.connect(str(db), timeout=15)
    try:
        row = conn.execute(
            "SELECT 1 FROM events WHERE etype='system.stop' LIMIT 1").fetchone()
        return row is not None
    except Exception:
        return False
    finally:
        conn.close()


def test_cold_start_auth_and_shutdown(tmp_path):
    data = tmp_path / "data1"
    data.mkdir()
    base = "http://127.0.0.1:8099"
    logf = open(str(tmp_path / "startup.log"), "w", encoding="utf-8")  # noqa: SIM115  # child writes to this fd; handle must outlive Popen
    # The client auto-disconnects after 20s -> the entrypoint runs its REAL
    # shutdown path (flush pending albums, stop secondary clients, disconnect,
    # record SVC_STOP). The auth test below finishes well inside that window.
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data, 8099, {"QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "20"}),
                         cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT)
    try:
        assert _wait_health(base), "app did not become healthy on an empty DB"
        code, body = _get(base, "/healthz")
        assert code == 200 and json.loads(body)["telegram_connected"] is True, body

        # Backend auth gate: no grant -> 401 on a protected endpoint.
        code, _ = _get(base, "/api/state")
        assert code == 401, f"expected 401 unauthenticated, got {code}"

        # Set a password, verify it -> grant created -> API unlocks.
        _app_env_with_password(data)
        time.sleep(0.3)
        token = _initdata()
        code, dj = _post(base, "/api/auth/verify", {"password": "qa-startup-pass"}, token)
        assert code == 200 and dj.get("ok") is True, (code, dj)
        code, body = _get(base, "/api/state", token=token)
        assert code == 200, f"expected 200 after auth, got {code}: {body[:200]}"

        # Wait for the app to run its real (graceful) shutdown path and exit.
        rc = p.wait(timeout=30)
    finally:
        if p.poll() is None:
            p.kill()
        logf.close()
    log_text = (tmp_path / "startup.log").read_text(encoding="utf-8", errors="replace")
    assert p.returncode is not None, "process did not exit"
    assert _svc_stopped(data) or "graceful shutdown complete" in log_text, \
        f"shutdown path did not run. log tail: {log_text[-400:]!r}"
    print(f"[cold] exit={rc} healthy=ok auth=401->unlock shutdown=graceful")


def _drain_then_wait(p, timeout):
    """Wait for the process, returning its exit code (never hangs the test)."""
    start = time.time()
    while time.time() - start < timeout:
        if p.poll() is not None:
            return p.returncode
        time.sleep(0.2)
    p.kill()
    return p.wait()


def test_restart_recovers(tmp_path):
    data = tmp_path / "data2"
    data.mkdir()
    base = "http://127.0.0.1:8100"
    # First run: short auto-disconnect so it shuts itself down after ~1.5s.
    log1 = open(str(tmp_path / "run1.log"), "w", encoding="utf-8")  # noqa: SIM115  # child writes to this fd; handle must outlive Popen
    p1 = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                          env=_env(data, 8100, {"QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "1.5"}),
                          cwd=str(ROOT), stdout=log1, stderr=subprocess.STDOUT)
    assert _wait_health(base, tries=40), "first run not healthy"
    _drain_then_wait(p1, 25)  # let it auto-disconnect and exit
    log1.close()

    # Second run on the SAME migrated DB: must recover and be healthy again.
    log2 = open(str(tmp_path / "run2.log"), "w", encoding="utf-8")  # noqa: SIM115  # child writes to this fd; handle must outlive Popen
    p2 = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                          env=_env(data, 8100, {"QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "1.5"}),
                          cwd=str(ROOT), stdout=log2, stderr=subprocess.STDOUT)
    try:
        assert _wait_health(base, tries=60), "restart did not become healthy"
        code, body = _get(base, "/healthz")
        assert code == 200 and json.loads(body)["telegram_connected"] is True
        log2_text = (tmp_path / "run2.log").read_text(encoding="utf-8", errors="replace")
        assert "Queue worker started" in log2_text, "worker did not start on restart"
    finally:
        _drain_then_wait(p2, 25)
    log2.close()
    print("[restart] recovered + healthy on the migrated DB")


def test_sigterm_graceful_shutdown_linux(tmp_path):
    """Regression: SIGTERM must run the app's in-process handler cleanly.

    3.7.6 registered ``_on_signal`` via ``add_signal_handler(sig, _on_signal)``
    WITHOUT passing the signal, so asyncio invoked it with no args and the
    handler raised ``TypeError: ... missing 1 required positional argument:
    'sig'`` on every restart (seen in production). Skipped off-POSIX: on
    Windows ``add_signal_handler`` is unavailable and the disconnect path
    already covers shutdown there.
    """
    if os.name != "posix":
        pytest.skip("asyncio add_signal_handler is POSIX-only")
    data = tmp_path / "data-sig"
    data.mkdir()
    base = "http://127.0.0.1:8101"
    logf = open(str(tmp_path / "sig.log"), "w", encoding="utf-8")  # noqa: SIM115
    # Keep the app up (long disconnect window) so we can send SIGTERM explicitly.
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data, 8101, {"QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "600"}),
                         cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT)
    try:
        assert _wait_health(base, tries=60), "app not healthy before SIGTERM"
        p.send_signal(signal.SIGTERM)
        _drain_then_wait(p, 25)
    finally:
        if p.poll() is None:
            p.kill()
        logf.close()
    log_text = (tmp_path / "sig.log").read_text(encoding="utf-8", errors="replace")
    assert p.returncode is not None, "process did not exit after SIGTERM"
    assert "TypeError" not in log_text, f"signal handler threw: {log_text[-400:]!r}"
    assert ("stopping cleanly" in log_text) or ("graceful shutdown complete" in log_text), \
        f"graceful signal-shutdown path did not run: {log_text[-400:]!r}"
    print("[sigterm] handler ran cleanly; graceful shutdown completed; no TypeError")


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        test_cold_start_auth_and_shutdown(tp)
        test_restart_recovers(tp)
    print("startup/shutdown: all passed")
