"""Scenario H — multi-user mode, through the REAL app.py entrypoint.

Runs ``python app.py`` with ``AUTH_REQUIRED=1`` and ``AUTH_MULTI_USER=1`` in an
isolated data dir, sets a password, and drives TWO different Telegram users
through the genuine auth path. Verifies the intended shared-catalog model:

  * each user must pass the per-user password grant (unified authorization);
  * once granted, both users access the SAME catalog (shared sources);
  * revoking one user's access blocks ONLY that user (the other keeps access);
  * a wrong password for a user does not unlock it (per-user streak is honored).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 8105
BASE = f"http://127.0.0.1:{PORT}"


def _env(data_dir: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "MYMP4_DATA_DIR": str(data_dir),
        "MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client",
        "BOT_TOKEN": "fake:token", "OWNER_ID": "12345", "TARGET_CHAT": "1001",
        "PORT": str(PORT), "AUTH_REQUIRED": "1", "AUTH_MULTI_USER": "1",
        "QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "60",
    })
    return env


def _req(path, token="", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data,
                                 method="POST" if body is not None else "GET")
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


def _initdata(user_id: int) -> str:
    import hashlib
    import hmac
    import json as _json
    import time as _time
    from urllib.parse import urlencode
    user = {"id": user_id, "first_name": "U", "username": f"u{user_id}"}
    fields = {"auth_date": str(int(_time.time())), "query_id": "q",
              "user": _json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", b"fake:token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_multi_user_shared_catalog_and_revocation(tmp_path):
    data = tmp_path / "du"
    data.mkdir()
    logf = open(str(tmp_path / "mu.log"), "w", encoding="utf-8")  # noqa: SIM115  # child writes to this fd; handle must outlive Popen
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=_env(data), cwd=str(ROOT), stdout=logf,
                         stderr=subprocess.STDOUT)
    try:
        # wait for healthy
        for _ in range(60):
            try:
                urllib.request.urlopen(BASE + "/healthz", timeout=2)
                break
            except Exception:
                time.sleep(0.4)
        # set a password (operator action)
        import sqlite3

        from app.core import password_auth as pa
        from app.core.db import Database
        conn = sqlite3.connect(str(data / "data.db"), timeout=30)
        Database(conn)
        pa.Access(conn).set_password("shared-secret")
        conn.commit(); conn.close()
        time.sleep(0.3)

        tok_a = _initdata(12345)   # the owner
        tok_b = _initdata(67890)   # a DIFFERENT user

        # 3.7.5: the owner authorizes B in the allow-list. A user not in the
        # list cannot use the shared password at all (the whole point of the
        # two-level model).
        code, j = _req("/api/access/users", tok_a, {"user_id": 67890})
        assert code == 200 and j.get("ok") is True, (code, j)

        # 1. Authenticated-but-ungranted: both blocked (403 = valid signature,
        #    no access grant). A request with no/invalid initdata would be 401.
        assert _req("/api/state", tok_a)[0] in (401, 403)
        assert _req("/api/state", tok_b)[0] in (401, 403)

        # 2. Both verify the shared password -> each gets a grant.
        code, j = _req("/api/auth/verify", tok_a, {"password": "shared-secret"})
        assert code == 200 and j.get("ok") is True, (code, j)
        code, j = _req("/api/auth/verify", tok_b, {"password": "shared-secret"})
        assert code == 200 and j.get("ok") is True, (code, j)

        # 3. Both now access the SAME catalog (shared sources).
        code_a, state_a = _req("/api/state", tok_a)
        code_b, state_b = _req("/api/state", tok_b)
        assert code_a == 200 and code_b == 200, (code_a, code_b)
        src_a = {s["id"] for s in state_a.get("sources", [])}
        src_b = {s["id"] for s in state_b.get("sources", [])}
        assert src_a and src_a == src_b, \
            f"catalog not shared: A={len(src_a)} B={len(src_b)}"

        # 4. Revoke user B only -> B blocked, A still has access.
        # (revoke is an admin action; use the Access store directly on the DB)
        conn = sqlite3.connect(str(data / "data.db"), timeout=30)
        pa.Access(conn).revoke(67890)
        conn.commit(); conn.close()
        time.sleep(0.3)
        assert _req("/api/state", tok_b)[0] in (401, 403), "revoked user B still has access"
        assert _req("/api/state", tok_a)[0] == 200, "owner A lost access after B's revocation"

        # 5. A wrong password for B does not unlock B.
        code, j = _req("/api/auth/verify", tok_b, {"password": "wrong"})
        assert code == 200 and j.get("ok") is not True
        assert _req("/api/state", tok_b)[0] in (401, 403)
    finally:
        p.terminate()
        try:
            p.wait(timeout=10)
        except Exception:
            p.kill()
        logf.close()
    print("[multi-user] shared catalog + per-user revocation verified")


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        test_multi_user_shared_catalog_and_revocation(Path(td))
    print("multi-user: passed")
