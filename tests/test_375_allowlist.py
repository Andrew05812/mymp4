"""3.7.5 — allow-list access control + private media protection.

Two-level access model:
  1. the owner (OWNER_ID) is implicit and always allowed (never loses access);
  2. every other Telegram user needs an explicit allowed_users row AND the shared
     password (7-day grant).

Knowing the password alone NEVER grants access to a user who is not in the list.
Revoke takes effect immediately; re-allow does NOT restore a stale session (the
user must re-authenticate). Media endpoints (frames / post media) are gated exactly
like the data API: unauth / revoked / locked / expired / not-in-list -> 401|403.

Covers §3 (allow-list), §4 (access rules + ordering) and §6 (media protection).
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import password_auth as pa
from app.core.db import Database

OWNER = 100
USER = 200
PWD = "shared-pw-123"

PORT = 8111
BASE = f"http://127.0.0.1:{PORT}"


# ---------------------------------------------------------------------------
# Unit tests of the allow-list logic (Access class, owner configured)
# ---------------------------------------------------------------------------
@pytest.fixture
def acc(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "a.db"))
    Database(conn)
    a = pa.Access(conn, owner_id=OWNER, open_access=False)  # legacy locked-down model
    a.set_password(PWD)
    yield a, conn
    conn.close()


def test_owner_always_allowed_nonowner_needs_list(acc):
    a, _ = acc
    assert a.is_allowed(OWNER) is True          # owner: implicit
    assert a.is_allowed(USER) is False          # not in the list


def test_password_alone_gives_no_access(acc):
    # The core 3.7.5 guarantee: knowing the shared password is NOT enough for a
    # user who is not in the allow-list.
    a, _ = acc
    r = a.verify(USER, PWD, now=1000.0)
    assert r["ok"] is False and r["status"] == "not_authorized"
    assert a.is_access_granted(USER, now=1001.0) is False


def test_add_then_grant(acc):
    a, _ = acc
    assert a.add_user(USER)["ok"] is True
    assert a.is_allowed(USER) is True
    r = a.verify(USER, PWD, now=1000.0)
    assert r["ok"] is True and r["status"] == "granted"
    assert a.is_access_granted(USER, now=1001.0) is True


def test_revoke_is_immediate(acc):
    a, _ = acc
    a.add_user(USER)
    a.verify(USER, PWD, now=1000.0)              # now granted
    assert a.is_access_granted(USER, now=1001.0) is True
    a.revoke_user(USER, reason="left the team")
    assert a.is_allowed(USER) is False
    assert a.is_access_granted(USER, now=1002.0) is False   # grant killed immediately
    assert a.state_of(USER, now=1002.0) == "revoked"
    # even the correct password no longer logs them in while revoked
    assert a.verify(USER, PWD, now=1003.0)["status"] == "not_authorized"


def test_reallow_does_not_restore_stale_session(acc):
    a, _ = acc
    a.add_user(USER)
    a.verify(USER, PWD, now=1000.0)              # granted
    a.revoke_user(USER)
    a.reallow_user(USER)
    # re-allowed, but the old (stolen/expired) grant is NOT restored: must re-auth
    assert a.is_allowed(USER) is True
    assert a.is_access_granted(USER, now=1001.0) is False
    assert a.state_of(USER, now=1001.0) == "awaiting_first_login"
    assert a.verify(USER, PWD, now=1002.0)["status"] == "granted"


def test_owner_add_rejects_self_and_invalid(acc):
    a, _ = acc
    assert a.add_user(OWNER)["ok"] is False      # owner is implicit, not addable
    assert a.add_user(0)["ok"] is False
    assert a.add_user(-5)["ok"] is False
    assert a.state_of(OWNER) == "owner"


def test_derived_states(acc):
    a, _ = acc
    assert a.state_of(OWNER, now=100.0) == "owner"
    assert a.state_of(USER, now=100.0) == "not_allowed"     # never added
    a.add_user(USER)
    assert a.state_of(USER, now=100.0) == "awaiting_first_login"
    a.verify(USER, PWD, now=100.0)
    assert a.state_of(USER, now=101.0) == "allowed"         # active grant
    # a fresh user locked out by 5 wrong attempts -> blocked
    u2 = 300
    a.add_user(u2)
    for i in range(5):
        a.verify(u2, "nope", now=5000.0 + i * 120)
    assert a.state_of(u2, now=5001.0) == "blocked"
    a.revoke_user(u2)
    assert a.state_of(u2, now=5002.0) == "revoked"


def test_list_users_and_search(acc):
    a, _ = acc
    a.add_user(201, username="alice", name="Alice A")
    a.add_user(202, username="bob", name="Bob B")
    a.add_user(203, name="Carol C")  # no username
    a.revoke_user(202)
    allu = a.list_users()
    assert {u["user_id"] for u in allu} == {201, 202, 203}
    by_id = {u["user_id"]: u for u in allu}
    assert by_id[202]["state"] == "revoked"
    # search by exact Telegram id
    assert [u["user_id"] for u in a.list_users(q="202")] == [202]
    # search by username (case-insensitive)
    assert [u["user_id"] for u in a.list_users(q="ALICE")] == [201]
    # search by name (Carol has no username)
    assert [u["user_id"] for u in a.list_users(q="carol")] == [203]


# ---------------------------------------------------------------------------
# HTTP: owner-only admin endpoints + the access/media flow through the real app
# ---------------------------------------------------------------------------
def _initdata(user_id: int) -> str:
    user = {"id": user_id, "first_name": "U", "username": f"u{user_id}"}
    fields = {"auth_date": str(int(time.time())), "query_id": "q",
              "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", b"fake:token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def _env(data: Path) -> dict:
    e = dict(os.environ)
    e.update({
        "MYMP4_DATA_DIR": str(data),
        "MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client",
        "BOT_TOKEN": "fake:token", "OWNER_ID": str(OWNER), "TARGET_CHAT": "1001",
        "PORT": str(PORT), "AUTH_REQUIRED": "1", "AUTH_MULTI_USER": "1",
        "AUTH_OPEN_ACCESS": "0",  # this suite tests the legacy allow-list model
        "QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "300",
    })
    return e


@pytest.fixture
def app(tmp_path):
    data = tmp_path / "a375"
    data.mkdir()
    (data / "frames").mkdir()
    (data / "frames" / "test.jpg").write_bytes(b"\xff\xd8\xff\xe0JPEG-bytes")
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
    assert healthy, "app not healthy:\n" + logf.read()
    logf.flush()
    yield data
    p.terminate()
    try:
        p.wait(timeout=15)
    except Exception:
        p.kill()
    logf.close()


def _req(path: str, token: str, body: dict | None = None):
    headers = {"X-Init-Data": token} if token else {}
    payload = json.dumps(body) if body is not None else None
    method = "POST" if payload is not None else "GET"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=15)
    c.request(method, path, body=payload, headers=headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, {}


def _bootstrapped(app) -> str:
    ot = _initdata(OWNER)
    code, j = _req("/api/auth/set-password", ot, {"password": PWD})
    assert code == 200 and j["ok"], (code, j)
    code, j = _req("/api/auth/verify", ot, {"password": PWD})
    assert code == 200 and j["ok"], (code, j)
    return ot


def test_owner_adds_and_lists_users(app):
    ot = _bootstrapped(app)
    code, j = _req("/api/access/users", ot,
                   {"user_id": USER, "username": "u200", "name": "Test User"})
    assert code == 200 and j["ok"], (code, j)
    code, j = _req("/api/access/users", ot)
    assert code == 200 and j["count"] == 1 and j["users"][0]["user_id"] == USER, (code, j)
    # adding the owner is rejected (the owner is implicit)
    code, j = _req("/api/access/users", ot, {"user_id": OWNER})
    assert code == 400, (code, j)


def test_non_owner_cannot_manage_access(app):
    ot = _bootstrapped(app)
    _req("/api/access/users", ot, {"user_id": USER})
    ut = _initdata(USER)
    # a non-owner cannot list / add / revoke / allow
    assert _req("/api/access/users", ut)[0] == 403
    assert _req("/api/access/users", ut, {"user_id": 555})[0] == 403
    assert _req(f"/api/access/users/{USER}/revoke", ut, {"reason": "x"})[0] == 403
    assert _req(f"/api/access/users/{USER}/allow", ut, {})[0] == 403


def test_revoke_blocks_data_and_media(app):
    ot = _bootstrapped(app)
    _req("/api/access/users", ot, {"user_id": USER})
    ut = _initdata(USER)
    assert _req("/api/auth/verify", ut, {"password": PWD})[1]["ok"] is True
    # authorized: data + media both work
    assert _req("/api/state", ut)[0] == 200
    assert _req("/api/frames/test.jpg", ut)[0] == 200
    # owner revokes -> immediate loss of data AND media
    assert _req(f"/api/access/users/{USER}/revoke", ot, {"reason": "left"})[0] == 200
    assert _req("/api/state", ut)[0] in (401, 403)
    assert _req("/api/frames/test.jpg", ut)[0] in (401, 403)


def test_reallow_requires_reauth(app):
    ot = _bootstrapped(app)
    _req("/api/access/users", ot, {"user_id": USER})
    ut = _initdata(USER)
    _req("/api/auth/verify", ut, {"password": PWD})
    _req(f"/api/access/users/{USER}/revoke", ot, {"reason": "x"})
    _req(f"/api/access/users/{USER}/allow", ot, {})
    # re-allowed but the old session is NOT restored: must re-authenticate
    assert _req("/api/state", ut)[0] in (401, 403)
    assert _req("/api/auth/verify", ut, {"password": PWD})[1]["ok"] is True
    assert _req("/api/state", ut)[0] == 200


def test_media_access_matrix(app):
    ot = _bootstrapped(app)
    # owner (authorized)
    assert _req("/api/frames/test.jpg", ot)[0] == 200
    # 1. no initData -> refused
    assert _req("/api/frames/test.jpg", "")[0] in (401, 403)
    # 2. not in the allow-list (even with the correct password) -> refused
    outsider = 999
    r = _req("/api/auth/verify", _initdata(outsider), {"password": PWD})
    assert r[1]["status"] == "not_authorized"
    assert _req("/api/frames/test.jpg", _initdata(outsider))[0] in (401, 403)
    # 3. a real list member who is revoked -> refused
    _req("/api/access/users", ot, {"user_id": USER})
    ut = _initdata(USER)
    _req("/api/auth/verify", ut, {"password": PWD})
    _req(f"/api/access/users/{USER}/revoke", ot, {"reason": "x"})
    assert _req("/api/frames/test.jpg", ut)[0] in (401, 403)
    # 4. a list member locked out (5 wrong) -> refused
    locked = 777
    _req("/api/access/users", ot, {"user_id": locked})
    lt = _initdata(locked)
    for _ in range(5):
        _req("/api/auth/verify", lt, {"password": "wrong"})
    assert _req("/api/frames/test.jpg", lt)[0] in (401, 403)


def test_known_media_link_by_unauthorized_is_refused(app):
    """Knowing a media URL / post id is useless without an authorized identity:
    a user outside the allow-list cannot fetch it, and a stale/revoked identity
    cannot either."""
    _bootstrapped(app)
    outsider = _initdata(888)
    assert _req("/api/frames/test.jpg", outsider)[0] in (401, 403)
    assert _req("/api/posts/1/media?pos=1", outsider)[0] in (401, 403)


def test_bad_initdata_does_not_crash(app):
    """A garbage initData must yield 401/403 (never a 500) on the media gate."""
    _bootstrapped(app)
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("GET", "/api/frames/test.jpg", headers={"X-Init-Data": "garbage"})
    assert c.getresponse().status in (401, 403)
    c.close()
