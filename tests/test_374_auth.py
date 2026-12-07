"""3.7.4 — mandatory password auth: safe bootstrap, admin revoke, 7-day grant,
and atomic (concurrency-safe) lockout accounting, through the REAL app.py
entrypoint with AUTH_REQUIRED=1 + AUTH_MULTI_USER=1 (the production profile).

Closes the gap where the first password could only be established by hand-editing
the DB (unsafe bootstrap). Now the owner sets/resets the password and revokes a
user through owner-identity-gated endpoints, and the failure counter is proven
atomic under parallel wrong attempts (the db-lock fix on /api/auth/verify).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 8107
BASE = f"http://127.0.0.1:{PORT}"
OWNER = 12345
USER_B = 67890
USER_C = 55000


def _env(data_dir: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "MYMP4_DATA_DIR": str(data_dir),
        "MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client",
        "BOT_TOKEN": "fake:token", "OWNER_ID": str(OWNER), "TARGET_CHAT": "1001",
        "PORT": str(PORT), "AUTH_REQUIRED": "1", "AUTH_MULTI_USER": "1",
        "QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "300",
    })
    return env


def _req(path, token="", body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    m = method or ("POST" if body is not None else "GET")
    req = urllib.request.Request(BASE + path, data=data, method=m)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Init-Data", token)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def _initdata(user_id: int) -> str:
    import hashlib
    import hmac
    from urllib.parse import urlencode
    user = {"id": user_id, "first_name": "U", "username": f"u{user_id}"}
    fields = {"auth_date": str(int(time.time())), "query_id": "q",
              "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", b"fake:token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


@pytest.fixture
def app(tmp_path):
    """A fresh real app.py (no password configured) with the production profile."""
    data = tmp_path / "a374"
    data.mkdir()
    logf = open(str(tmp_path / "app.log"), "w", encoding="utf-8")  # noqa: SIM115
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data), cwd=str(ROOT), stdout=logf,
                         stderr=subprocess.STDOUT)
    healthy = False
    for _ in range(80):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=2)
            healthy = True
            break
        except Exception:
            time.sleep(0.4)
    assert healthy, "app did not become healthy:\n" + logf.read()
    logf.flush()
    yield p, data
    p.terminate()
    try:
        p.wait(timeout=15)
    except Exception:
        p.kill()
    logf.close()


def _db(data: Path):
    return sqlite3.connect(str(data / "data.db"), timeout=30)


def _allow(ot: str, user_id: int) -> None:
    """Owner adds user_id to the allow-list (3.7.5). A user who is not in the
    list cannot even attempt the password gate, so every multi-user scenario
    first authorizes the user explicitly."""
    code, j = _req("/api/access/users", ot, {"user_id": user_id})
    assert code == 200 and j["ok"], (code, j)


# -- bootstrap --------------------------------------------------------------
def test_bootstrap_and_reset_via_api(app):
    p, data = app
    ot = _initdata(OWNER)
    # no password initially
    code, j = _req("/api/auth/status", ot)
    assert code == 200 and j["password_configured"] is False
    # owner bootstraps the first password
    code, j = _req("/api/auth/set-password", ot, {"password": "bootstrap-pw-1"})
    assert code == 200 and j["ok"] is True and j["initialized"] is True, (code, j)
    code, j = _req("/api/auth/status", ot)
    assert j["password_configured"] is True
    # owner can now verify with the new password
    code, j = _req("/api/auth/verify", ot, {"password": "bootstrap-pw-1"})
    assert code == 200 and j["ok"] is True
    # the password hash is stored (never plaintext)
    h = _db(data).execute(
        "SELECT value FROM settings WHERE key='auth.password_hash'").fetchone()
    assert h and "bootstrap-pw-1" not in h[0] and h[0]
    # owner resets the password; old one stops working
    code, j = _req("/api/auth/set-password", ot, {"password": "second-pw-1234"})
    assert code == 200 and j["initialized"] is False  # a reset, not a bootstrap
    assert _req("/api/auth/verify", ot, {"password": "bootstrap-pw-1"})[1]["ok"] is False
    assert _req("/api/auth/verify", ot, {"password": "second-pw-1234"})[1]["ok"] is True


def test_non_owner_cannot_manage_password_or_revoke(app):
    p, data = app
    # a non-owner cannot bootstrap / reset the password
    code, _j = _req("/api/auth/set-password", _initdata(USER_B), {"password": "hacker-pw-123"})
    assert code == 403, (code, _j)
    # password is still NOT configured (the attempt was rejected, not applied)
    code, j = _req("/api/auth/status", _initdata(OWNER))
    assert j["password_configured"] is False
    # and a non-owner cannot revoke anyone (even the owner)
    code, _j = _req("/api/auth/revoke", _initdata(USER_B), {"user_id": OWNER})
    assert code == 403, (code, _j)


def test_short_password_rejected_at_creation(app):
    p, data = app
    # the creation endpoint enforces a real floor (>= 8 chars)
    code, _j = _req("/api/auth/set-password", _initdata(OWNER), {"password": "short"})
    assert code == 422, (code, _j)


# -- revoke -----------------------------------------------------------------
def test_revoke_and_reauth_via_api(app):
    p, data = app
    ot, bt = _initdata(OWNER), _initdata(USER_B)
    _req("/api/auth/set-password", ot, {"password": "shared-pw-1234"})
    _allow(ot, USER_B)  # 3.7.5: B must be in the allow-list to use the password
    assert _req("/api/auth/verify", ot, {"password": "shared-pw-1234"})[1]["ok"]
    assert _req("/api/auth/verify", bt, {"password": "shared-pw-1234"})[1]["ok"]
    assert _req("/api/state", bt)[0] == 200  # B has access
    # owner revokes B
    code, j = _req("/api/auth/revoke", ot, {"user_id": USER_B})
    assert code == 200 and j["revoked"] is True, (code, j)
    assert _req("/api/state", bt)[0] in (401, 403)  # B blocked immediately
    assert _req("/api/state", ot)[0] == 200  # owner unaffected
    # B can regain access by re-authenticating
    assert _req("/api/auth/verify", bt, {"password": "shared-pw-1234"})[1]["ok"]
    assert _req("/api/state", bt)[0] == 200


# -- 7-day grant ------------------------------------------------------------
def test_seven_day_grant(app):
    p, data = app
    ot = _initdata(OWNER)
    _req("/api/auth/set-password", ot, {"password": "shared-pw-1234"})
    code, j = _req("/api/auth/verify", ot, {"password": "shared-pw-1234"})
    assert code == 200 and j["ok"]
    grant_seconds = j["expires_at"] - time.time()
    assert 7 * 86400 - 120 < grant_seconds <= 7 * 86400, grant_seconds


# -- concurrency (atomic fails counting) ------------------------------------
def test_concurrent_wrong_attempts_are_atomic(app):
    p, data = app
    ot = _initdata(OWNER)
    _req("/api/auth/set-password", ot, {"password": "real-pw-12345"})
    _allow(ot, USER_C)  # 3.7.5: C must be allowed for its attempts to reach lockout
    N = 30
    ct = _initdata(USER_C)

    def one(_):
        _req("/api/auth/verify", ct, {"password": "wrong"})

    with ThreadPoolExecutor(max_workers=N) as ex:
        list(ex.map(one, range(N)))
    row = _db(data).execute(
        "SELECT fails, locked_until FROM access_attempts WHERE user_id=?", (USER_C,)).fetchone()
    assert row is not None, "no attempt rows recorded"
    fails, locked_until = row
    # The first 5 wrong attempts increment the streak atomically; the 5th applies
    # the 1-minute lock. Every attempt after that is rejected as "locked" and does
    # NOT increment (verify() short-circuits before counting). So the counter must
    # land on EXACTLY 5 -- a lost read-modify-write (the pre-fix race) would leave
    # it below 5. The lock must also be active.
    assert fails == 5, f"expected the atomic count to cap at 5, got {fails}"
    assert locked_until and locked_until > time.time(), "no active lock after 5 failures"
