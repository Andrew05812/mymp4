"""3.7.4 — file-serving security regression tests for the public frame/media
endpoints (``GET /api/frames/{name}``, ``GET /api/posts/{id}/media``).

The guard is ``_safe_under``: it returns the resolved path only if it is a real
FILE strictly inside the base directory. These tests lock in the 3.7.3
hardening against path traversal and symlink escape, then prove through raw
HTTP that the frame endpoint serves a normal frame (200) and leaks nothing on
traversal / wrong extension (404, never the file, never a 500).
"""
from __future__ import annotations

import http.client
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api.ops import _safe_under

PORT = 8109


def _initdata(user_id: int) -> str:
    import hashlib
    import hmac
    import json
    from urllib.parse import urlencode
    user = {"id": user_id, "first_name": "U", "username": f"u{user_id}"}
    fields = {"auth_date": str(int(time.time())), "query_id": "q",
              "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", b"fake:token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


# ---------------------------------------------------------------------------
# Unit tests of the guard itself (the definitive security proof)
# ---------------------------------------------------------------------------
@pytest.fixture
def layout(tmp_path):
    base = tmp_path / "frames"; base.mkdir()
    (base / "ok.png").write_bytes(b"\x89PNG-data")
    (base / "note.txt").write_bytes(b"inside, wrong ext")
    outside = tmp_path / "outside"; outside.mkdir()
    (outside / "passwd.txt").write_bytes(b"TOP-SECRET-OUTSIDE")
    return base, outside


def test_normal_file_inside_is_allowed(layout):
    base, _ = layout
    assert _safe_under(base, base / "ok.png") is not None


def test_dotdot_traversal_blocked(layout):
    base, _ = layout
    assert _safe_under(base, base / ".." / "outside" / "passwd.txt") is None


def test_nested_dotdot_traversal_blocked(layout):
    base, _ = layout
    assert _safe_under(base, base / "a" / ".." / ".." / "outside" / "passwd.txt") is None


def test_absolute_path_outside_blocked(tmp_path, layout):
    base, outside = layout
    # an absolute path that is not under base must be rejected
    assert _safe_under(base, outside / "passwd.txt") is None
    assert _safe_under(base, Path(os.devnull)) is None


def test_symlink_escape_blocked(layout):
    base, outside = layout
    link = base / "evil.png"
    try:
        os.symlink(outside / "passwd.txt", link)
    except OSError:
        pytest.skip("symlink creation not permitted here")
    try:
        assert _safe_under(base, link) is None  # resolves to outside -> rejected
    finally:
        os.unlink(link)


def test_symlinked_directory_escape_blocked(layout):
    base, outside = layout
    dlink = base / "dlink"
    try:
        os.symlink(outside, dlink)
    except OSError:
        pytest.skip("symlink creation not permitted here")
    try:
        assert _safe_under(base, dlink / "passwd.txt") is None
    finally:
        os.unlink(dlink)


def test_directory_is_not_served(layout):
    base, _ = layout
    assert _safe_under(base, base) is None  # a directory, not a file


def test_missing_file_is_none(layout):
    base, _ = layout
    assert _safe_under(base, base / "nope.png") is None


def test_null_byte_is_none(layout):
    base, _ = layout
    assert _safe_under(base, base / "a\x00b.png") is None


def test_trailing_dotdot_never_reaches_outside(layout):
    # Even a bare ".." resolves to the parent of base -> not inside base.
    base, _ = layout
    assert _safe_under(base, base / "..") is None


def test_file_inside_but_wrong_ext_is_still_under(layout):
    # _safe_under only enforces containment + file; the EXTENSION is the
    # caller's concern (the frame route adds the suffix check).
    base, _ = layout
    assert _safe_under(base, base / "note.txt") is not None


# ---------------------------------------------------------------------------
# Through the API: raw HTTP against a real app (no client-side path rewriting)
# ---------------------------------------------------------------------------
@pytest.fixture
def frame_app(tmp_path):
    data = tmp_path / "a374fs"; data.mkdir()
    frames = data / "frames"; frames.mkdir()
    (frames / "valid.png").write_bytes(b"\x89PNG-real-frame")
    env = dict(os.environ)
    env.update({
        "MYMP4_DATA_DIR": str(data),
        "MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client",
        "BOT_TOKEN": "fake:token", "OWNER_ID": "12345", "TARGET_CHAT": "1001",
        "PORT": str(PORT), "QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "300",
        # Pin the access gate OFF explicitly: this fixture assumes gate-off,
        # but Popen(cwd=ROOT) lets python-dotenv pick up the production .env
        # (AUTH_REQUIRED=1, AUTH_MULTI_USER=1), which 403s the test's forged
        # uid (the 3 known failures of 2026-12-11/12). Explicit env wins
        # over dotenv, so the test is deterministic on any machine.
        "AUTH_REQUIRED": "0", "AUTH_MULTI_USER": "0",
    })
    logf = open(str(tmp_path / "fs.log"), "w", encoding="utf-8")  # noqa: SIM115
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=env, cwd=str(ROOT), stdout=logf,
                         stderr=subprocess.STDOUT)
    healthy = False
    for _ in range(80):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2)
            healthy = True; break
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


def _raw_get(path: str, initdata: str = ""):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    headers = {"X-Init-Data": initdata} if initdata else {}
    c.request("GET", path, headers=headers)
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body


def test_frame_endpoint_http_unauthorized_blocked(frame_app):
    # 3.7.5: media is private -- without a valid Telegram initData the frame
    # endpoint must refuse (403), not serve the file.
    code, _body = _raw_get("/api/frames/valid.png")
    assert code in (401, 403), (code,)


def test_frame_endpoint_http(frame_app):
    data = frame_app
    init = _initdata(12345)  # valid owner initData (gate off -> signature only)
    # a normal frame is served to an authorized caller
    code, body = _raw_get("/api/frames/valid.png", init)
    assert code == 200 and body == b"\x89PNG-real-frame", (code, body[:20])
    # missing file -> 404
    assert _raw_get("/api/frames/nope.png", init)[0] == 404
    # wrong extension (a real file inside the dir) -> 404, not served
    (data / "frames" / "x.txt").write_bytes(b"notanimage")
    assert _raw_get("/api/frames/x.txt", init)[0] == 404
    # traversal, sent RAW (percent-encoded separators, no client normalization)
    for evil in ("/api/frames/..%2f..%2fetc%2fpasswd",
                 "/api/frames/../../../../etc/passwd",
                 "/api/frames/..%252f..%252fetc"):
        code, body = _raw_get(evil, init)
        assert code == 404, (evil, code)
        assert b"TOP-SECRET" not in body and b"root:" not in body  # nothing leaked
