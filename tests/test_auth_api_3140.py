"""3.14.0 / FR-10 §3.3 — owner password-gate management through the REAL app
(API level, production profile AUTH_REQUIRED=1 + AUTH_MULTI_USER=1).

Proves at the endpoint layer: non-owner gets 403 on every management call;
disabling without confirm is refused; gate-off grants a user through
/api/auth/status WITHOUT a password (identity only); change-password requires
the old one (403) and revokes other grants by default; revoke-others needs
confirm. No lockout ladder is exercised against any real account — all
wrong-password checks use the synthetic test user U1.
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
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 8131
BASE = f"http://127.0.0.1:{PORT}"
OWNER = 31400
U1 = 31401
U2 = 31402
PWD = "owner-pass-3140"
PWD_NEW = "owner-pass-3140-v2"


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
    data = tmp_path / "a3140api"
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


@pytest.fixture
def seeded(app):
    """Owner bootstraps the password; U1 and U2 are allowed; both logged in."""
    p, data = app
    ot = _initdata(OWNER)
    code, j = _req("/api/auth/set-password", ot, {"password": PWD})
    assert code == 200 and j["ok"], (code, j)
    for u in (U1, U2):
        code, j = _req("/api/access/users", ot, {"user_id": u})
        assert code == 200, (code, j)
        code, j = _req("/api/auth/verify", _initdata(u), {"password": PWD})
        assert code == 200 and j["ok"], (code, j)
    return p, data, ot


def test_non_owner_cannot_manage_gate(app):
    p, data = app
    ot = _initdata(OWNER)
    _req("/api/auth/set-password", ot, {"password": PWD})
    ut = _initdata(U1)
    # non-owner: every management endpoint is 403 BEFORE any state change
    code, _ = _req("/api/auth/settings", ut)
    assert code == 403
    code, _ = _req("/api/auth/gate", ut, {"enabled": False, "confirm": True})
    assert code == 403
    code, _ = _req("/api/auth/change-password", ut,
                   {"old_password": PWD, "new_password": PWD_NEW,
                    "confirm": PWD_NEW})
    assert code == 403
    code, _ = _req("/api/auth/revoke-others", ut, {"confirm": True})
    assert code == 403
    # gate is still ON for everyone
    code, j = _req("/api/auth/status", ot)
    assert code == 200 and j["gate_enabled"] is True


def test_disable_needs_confirm_then_auto_grant(seeded):
    p, data, ot = seeded
    # without confirm: refused, nothing changes
    code, j = _req("/api/auth/gate", ot, {"enabled": False})
    assert code == 400
    # with confirm: off
    code, j = _req("/api/auth/gate", ot, {"enabled": False, "confirm": True})
    assert code == 200 and j["gate_enabled"] is False, (code, j)
    # U2's existing grant is untouched, but a FRESH user gets in with NO
    # password at all — the status call itself grants (identity only).
    u3 = 31403
    code, j = _req("/api/access/users", ot, {"user_id": u3})
    assert code == 200
    code, j = _req("/api/auth/status", _initdata(u3))
    assert code == 200
    assert j["authenticated"] is True and j["gate_enabled"] is False, j
    # revoked users still cannot pass even with the gate off
    _req(f"/api/access/users/{u3}/revoke", ot, {"reason": "test"})
    code, j = _req("/api/auth/status", _initdata(u3))
    assert j["authenticated"] is False


def test_reenable_restores_password_gate(seeded):
    p, data, ot = seeded
    _req("/api/auth/gate", ot, {"enabled": False, "confirm": True})
    code, j = _req("/api/auth/gate", ot, {"enabled": True, "confirm": True})
    assert code == 200 and j["gate_enabled"] is True
    # a brand-new user WITHOUT a grant now hits the password form again
    u3 = 31404
    _req("/api/access/users", ot, {"user_id": u3})
    code, j = _req("/api/auth/status", _initdata(u3))
    assert j["authenticated"] is False
    code, j = _req("/api/auth/verify", _initdata(u3), {"password": PWD})
    assert code == 200 and j["ok"] is True


def test_change_password_wrong_old_and_revoke(seeded):
    p, data, ot = seeded
    # wrong old password -> 403, nothing changes
    code, j = _req("/api/auth/change-password", ot,
                   {"old_password": "wrong", "new_password": PWD_NEW,
                    "confirm": PWD_NEW})
    assert code == 403
    # confirm mismatch -> 400
    code, _ = _req("/api/auth/change-password", ot,
                   {"old_password": PWD, "new_password": PWD_NEW,
                    "confirm": "different-pw-x"})
    assert code == 400
    # happy path: old verified, grants of others revoked by default
    code, j = _req("/api/auth/change-password", ot,
                   {"old_password": PWD, "new_password": PWD_NEW,
                    "confirm": PWD_NEW})
    assert code == 200 and j["ok"] is True and j["revoked_grants"] >= 1, (code, j)
    # U1 must re-authenticate: old password no longer works
    code, j = _req("/api/auth/verify", _initdata(U1), {"password": PWD})
    assert j["ok"] is False
    code, j = _req("/api/auth/verify", _initdata(U1), {"password": PWD_NEW})
    assert j["ok"] is True


def test_revoke_others_requires_confirm(seeded):
    p, data, ot = seeded
    code, _ = _req("/api/auth/revoke-others", ot, {"confirm": False})
    assert code == 400
    code, j = _req("/api/auth/revoke-others", ot, {"confirm": True})
    assert code == 200 and j["revoked_grants"] >= 1
    # U1 lost the grant; owner is implicit (is_owner — no grant row needed)
    code, j = _req("/api/auth/status", _initdata(U1))
    assert j["authenticated"] is False
    code, j = _req("/api/auth/status", ot)
    assert j["is_owner"] is True and j["allowed"] is True


def test_settings_shape_and_no_secret_leak(seeded):
    p, data, ot = seeded
    code, j = _req("/api/auth/settings", ot)
    assert code == 200
    assert set(j) >= {"gate_enabled", "password_configured", "access_days",
                      "user_count", "active_grants", "open_access"}
    blob = json.dumps(j)
    assert PWD not in blob and "pbkdf2$" not in blob and "$argon2" not in blob
