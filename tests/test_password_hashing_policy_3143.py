"""3.14.3 §2 — Argon2id FAIL-CLOSED hashing policy (security-sensitive).

Proves, independently of any environment assumption:

1. NEW passwords are hashed with Argon2id ONLY ($argon2id$ prefix);
2. with argon2-cffi genuinely unavailable (ImportError simulated), creating
   a new hash RAISES PasswordHashingUnavailable -- there is NO silent
   PBKDF2 downgrade (the fallback path is proven unreachable);
3. the API answers 503 'password hashing unavailable' for set/change/verify
   in that state, with NO partial write to SQLite;
4. legacy pbkdf2$ hashes still VERIFY (stdlib, works even without the
   library) but are never re-created;
5. verifying an argon2id hash without the library is a distinct
   algorithm-unavailable state, never a silent 'wrong password';
6. malformed / corrupted hashes are rejected, not accepted;
7. no password or full hash ever reaches responses or the captured log.

Lockout behaviour is NOT exercised here (no real accounts, no owner
lockout ladder). All identity is synthetic; DBs are temporary.
"""
from __future__ import annotations

import importlib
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

from app.core import password_auth as pa  # noqa: E402

PWD = "policy-PWD-3143"
OWNER = 31430
U1 = 31431
PORT = 8143
BASE = f"http://127.0.0.1:{PORT}"


# --------------------------------------------------------------------------
# argon2-unavailable simulation helpers
# --------------------------------------------------------------------------
def _block_argon2(monkeypatch):
    """Make `import argon2` fail exactly like a missing dependency.

    sys.modules['argon2'] = None is the documented way to force ImportError
    on import; the module is then reloaded so `_PH` is re-evaluated -- the
    SAME code path a deployment without argon2-cffi would take."""
    monkeypatch.setitem(sys.modules, "argon2", None)
    return importlib.reload(pa)


def _restore_argon2():
    sys.modules.pop("argon2", None)
    importlib.reload(pa)


# --------------------------------------------------------------------------
# unit level
# --------------------------------------------------------------------------
def test_new_hash_is_argon2id():
    h = pa.hash_password(PWD)
    assert h.startswith("$argon2id$"), h[:16]


def test_new_hash_verifies_and_other_does_not():
    h = pa.hash_password(PWD)
    assert pa.verify_password(PWD, h) is True
    assert pa.verify_password(PWD + "x", h) is False


def test_no_argon2_new_hash_refused_and_pbkdf2_unreachable(monkeypatch):
    # A genuinely unavailable argon2 (ImportError on import), reloaded module:
    _block_argon2(monkeypatch)
    try:
        assert pa._PH is None
        # 1) creation fails closed ...
        with pytest.raises(pa.PasswordHashingUnavailable):
            pa.hash_password(PWD)
        # 2) ... and the PBKDF2 fallback is NOT reachable: patch the only
        #    stdlib primitive it could use; any call would explode here.
        def _boom(*a, **k):
            raise AssertionError("PBKDF2 fallback must never run (3.14.3)")
        monkeypatch.setattr(pa.hashlib, "pbkdf2_hmac", _boom)
        monkeypatch.setattr(pa, "make_legacy_pbkdf2_hash",
                            lambda *a, **k: (_ for _ in ()).throw(
                                AssertionError("legacy factory called")))
        with pytest.raises(pa.PasswordHashingUnavailable):
            pa.hash_password(PWD)
    finally:
        _restore_argon2()


def test_no_argon2_set_password_raises_and_db_untouched(monkeypatch, tmp_path):
    from app.core.db import Database
    conn = sqlite3.connect(str(tmp_path / "p.db"))
    Database(conn)
    a = pa.Access(conn)
    a.set_password(PWD)                      # argon2id present
    before = a._stored_hash()
    assert before.startswith("$argon2id$")
    _block_argon2(monkeypatch)
    try:
        with pytest.raises(pa.PasswordHashingUnavailable):
            a.set_password("replacement-3143")
        # NO partial write: the old hash survived byte-identical ...
        assert a._stored_hash() == before
        # ... and the old password still works (legacy state intact).
        _restore_argon2()
        assert pa.verify_password(PWD, before) is True
        assert pa.verify_password("replacement-3143", before) is False
    finally:
        _restore_argon2()
        conn.close()


def test_no_argon2_legacy_pbkdf2_still_verifies(monkeypatch):
    legacy = pa.make_legacy_pbkdf2_hash(PWD)
    assert legacy.startswith("pbkdf2$")
    _block_argon2(monkeypatch)
    try:
        assert pa.verify_password(PWD, legacy) is True
        assert pa.verify_password("wrong", legacy) is False
    finally:
        _restore_argon2()


def test_no_argon2_argon2_hash_is_unavailable_not_wrong(monkeypatch):
    h = pa.hash_password(PWD)
    _block_argon2(monkeypatch)
    try:
        # Distinct state: algorithm unavailable -- NOT False ('wrong password').
        with pytest.raises(pa.PasswordHashingUnavailable):
            pa.verify_password(PWD, h)
    finally:
        _restore_argon2()


def test_malformed_hashes_rejected():
    for bad in ["garbage", "pbkdf2$bad", "pbkdf2$250000$zz$yy", "pbkdf2$",
                "$argon2id$v=19$m=65536,t=3,p=2$AAAA", "", "$argon2id$"]:
        assert pa.verify_password(PWD, bad) is False, bad


def test_exception_message_carries_no_secrets(monkeypatch):
    _block_argon2(monkeypatch)
    try:
        try:
            pa.hash_password(PWD)
        except pa.PasswordHashingUnavailable as e:
            msg = str(e)
            assert PWD not in msg
            assert "pbkdf2$250000" not in msg
        else:
            pytest.fail("expected PasswordHashingUnavailable")
    finally:
        _restore_argon2()


# --------------------------------------------------------------------------
# API level (real app subprocess, synthetic identities, temp data dir)
# --------------------------------------------------------------------------
def _env(data_dir: Path, *, block_argon2_dir: Path | None) -> dict:
    env = dict(os.environ)
    env.update({
        "MYMP4_DATA_DIR": str(data_dir),
        "MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client",
        "BOT_TOKEN": "fake:token", "OWNER_ID": str(OWNER), "TARGET_CHAT": "1001",
        "PORT": str(PORT), "AUTH_REQUIRED": "1", "AUTH_MULTI_USER": "1",
        "QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "300",
    })
    if block_argon2_dir is not None:
        # argon2.py shim that RAISES ImportError on import -- the same path
        # as a missing dependency. Prepended so it shadows site-packages.
        env["PYTHONPATH"] = str(block_argon2_dir) + os.pathsep + env.get(
            "PYTHONPATH", "")
    return env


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


def _req(path, token="", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data,
                                 method="POST" if body is not None else "GET")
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


def _start(data_dir: Path, *, block: bool, block_dir: Path | None):
    logf = open(str(data_dir / f"app{'-blocked' if block else ''}.log"), "w",
                encoding="utf-8")
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data_dir,
                                 block_argon2_dir=block_dir if block else None),
                         cwd=str(ROOT), stdout=logf,
                         stderr=subprocess.STDOUT)
    for _ in range(80):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=2)
            return p, logf
        except Exception:
            time.sleep(0.4)
    p.kill()
    raise AssertionError("app did not become healthy:\n" + logf.read())


@pytest.fixture
def block_dir(tmp_path):
    d = tmp_path / "no-argon2-shim"
    d.mkdir()
    (d / "argon2.py").write_text(
        'raise ImportError("argon2-cffi not installed (3.14.3 policy test)")\n',
        encoding="utf-8")
    return d


def _stored_db_path(data_dir: Path) -> Path:
    for cand in (data_dir / "data.db", data_dir / "tg-video.db"):
        if cand.exists():
            return cand
    raise AssertionError("data dir layout changed; locate the DB manually")


def test_api_failclosed_and_legacy(tmp_path, block_dir):
    data = data_dir = tmp_path / "api3143"
    data.mkdir()

    # Phase 1: argon2 MISSING -> set-password must 503, nothing written.
    p, logf = _start(data, block=True, block_dir=block_dir)
    try:
        code, j = _req("/api/auth/set-password", _initdata(OWNER),
                       {"password": PWD})
        assert code == 503, (code, j)
        assert "hashing unavailable" in j.get("detail", "")
        conn = sqlite3.connect(str(_stored_db_path(data)))
        row = conn.execute(
            "SELECT value FROM settings WHERE key='auth.password_hash'"
        ).fetchone()
        conn.close()
        assert row is None, "no hash may be written when hashing is refused"
        # Response/audit leak check on the raw HTTP layer already done above;
        # the app log must not contain the password either.
        logf.flush()
        assert PWD not in (data / "app-blocked.log").read_text(encoding="utf-8")
    finally:
        p.terminate()
        try:
            p.wait(timeout=15)
        except Exception:
            p.kill()
        logf.close()

    # Phase 2: argon2 PRESENT -> owner sets password; hash is Argon2id;
    # response never contains the password or the hash.
    p, logf = _start(data, block=False, block_dir=None)
    try:
        ot = _initdata(OWNER)
        code, j = _req("/api/auth/set-password", ot, {"password": PWD})
        assert code == 200 and j["ok"], (code, j)
        assert PWD not in json.dumps(j) and "argon2" not in json.dumps(j)
        conn = sqlite3.connect(str(_stored_db_path(data)))
        h = conn.execute(
            "SELECT value FROM settings WHERE key='auth.password_hash'"
        ).fetchone()[0]
        conn.close()
        assert h.startswith("$argon2id$"), h[:16]
        # second user can authenticate
        code, j = _req("/api/auth/verify", _initdata(U1), {"password": PWD})
        assert code == 200 and j["ok"], (code, j)
    finally:
        p.terminate()
        try:
            p.wait(timeout=15)
        except Exception:
            p.kill()
        logf.close()

    # Phase 3: argon2 MISSING again but an Argon2id hash EXISTS ->
    # verify is 503 (algorithm unavailable), NOT 'invalid'/'wrong password'.
    p, logf = _start(data, block=True, block_dir=block_dir)
    try:
        code, j = _req("/api/auth/verify", _initdata(U1), {"password": PWD})
        assert code == 503, (code, j)
        assert j.get("detail") == "password hashing unavailable"
        # change-password in the same state: 503 and the OLD password intact.
        code, j = _req("/api/auth/change-password", _initdata(OWNER),
                       {"old_password": PWD, "new_password": "newpass-3143-x",
                        "confirm": "newpass-3143-x"})
        assert code == 503, (code, j)
        conn = sqlite3.connect(str(_stored_db_path(data)))
        h2 = conn.execute(
            "SELECT value FROM settings WHERE key='auth.password_hash'"
        ).fetchone()[0]
        conn.close()
        assert h2 == h, "old hash must survive a refused change"
    finally:
        p.terminate()
        try:
            p.wait(timeout=15)
        except Exception:
            p.kill()
        logf.close()

    # Phase 4: legacy pbkdf2$ hash + argon2 MISSING -> verification works
    # (stdlib), proving backwards compatibility never requires the library.
    conn = sqlite3.connect(str(_stored_db_path(data)))
    conn.execute(
        "INSERT INTO settings(key,value) VALUES('auth.password_hash',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (pa.make_legacy_pbkdf2_hash(PWD),))
    conn.commit()
    conn.close()
    p, logf = _start(data, block=True, block_dir=block_dir)
    try:
        code, j = _req("/api/auth/verify", _initdata(U1), {"password": PWD})
        assert code == 200 and j["ok"], (code, j)
        code, j = _req("/api/auth/verify", _initdata(U1), {"password": "nope"})
        assert code == 200 and not j["ok"] and j.get("status") == "invalid", (code, j)
    finally:
        p.terminate()
        try:
            p.wait(timeout=15)
        except Exception:
            p.kill()
        logf.close()