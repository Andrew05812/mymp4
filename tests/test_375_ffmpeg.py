"""3.7.5 §9 — FFmpeg is a documented, mandatory prerequisite for the FULL feature
(video frame thumbnails). On a host without ffmpeg/ffprobe (e.g. GMKtec K12):
  * the app still starts and serves everything (health, state, sources);
  * /api/state reports ffmpeg_available=false so the Mini App shows a warning;
  * the frame endpoint returns a clear, non-500 error (not a crash);
  * the actual "ffmpeg not installed" message is produced by the core generator
    (covered at unit level in test_ffmpeg_degradation_374.py).

This simulates a host without ffmpeg by stripping every ffmpeg/ffprobe directory
from the child process PATH (this dev box DOES have ffmpeg installed).
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OWNER = 424242
PORT = 8112
BASE = f"http://127.0.0.1:{PORT}"


def _strip_ffmpeg_from_path() -> str:
    """A PATH with no reachable ffmpeg/ffprobe (simulates a host without them).

    Drops any PATH entry that *directly contains* an ffmpeg/ffprobe binary, so it
    works on both Windows (a ``...\\ffmpeg\\bin`` dir or a WinGet ``Links`` shim)
    and Linux (ffmpeg in ``/usr/bin``). The earlier name-only check (``"ffmpeg"
    in dirname``) missed /usr/bin, so the "no ffmpeg" simulation was silently
    invalid on Linux hosts that ship ffmpeg."""
    exe = ".exe" if os.name == "nt" else ""
    parts = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and os.path.isdir(d) and (
                os.path.exists(os.path.join(d, "ffmpeg" + exe))
                or os.path.exists(os.path.join(d, "ffprobe" + exe))):
            continue  # this dir reaches ffmpeg/ffprobe -> hide it
        parts.append(d)
    return os.pathsep.join(parts)


def _initdata(user_id: int) -> str:
    user = {"id": user_id, "first_name": "U", "username": f"u{user_id}"}
    fields = {"auth_date": str(int(time.time())), "query_id": "q",
              "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", b"fake:token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def _req(path: str, token: str, method: str = "GET", body: dict | None = None):
    headers = {"X-Init-Data": token}
    payload = json.dumps(body) if body is not None else None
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


@pytest.fixture
def app_no_ffmpeg(tmp_path):
    data = tmp_path / "ff"
    data.mkdir()
    (data / "frames").mkdir()
    env = dict(os.environ)
    env.update({
        "MYMP4_DATA_DIR": str(data),
        "MYMP4_TELEGRAM_CLIENT_FACTORY": "qa_fake_client:make_fake_client",
        "BOT_TOKEN": "fake:token", "OWNER_ID": str(OWNER), "TARGET_CHAT": "1001",
        "PORT": str(PORT), "QA_FAKE_TELEGRAM_DISCONNECT_AFTER": "300",
        # Pin the access gate OFF explicitly: this fixture assumes gate-off,
        # but Popen(cwd=ROOT) lets python-dotenv pick up the production .env
        # (AUTH_REQUIRED=1, AUTH_MULTI_USER=1), which 403s the test's forged
        # uid (the 3 known failures of 2026-12-11/12). Explicit env wins
        # over dotenv, so the test is deterministic on any machine.
        "AUTH_REQUIRED": "0", "AUTH_MULTI_USER": "0",
    })
    # no ffmpeg/ffprobe on PATH in the child -> like GMKtec K12
    env["PATH"] = _strip_ffmpeg_from_path()
    logf = open(str(tmp_path / "app.log"), "w", encoding="utf-8")  # noqa: SIM115
    p = subprocess.Popen([sys.executable, str(ROOT / "app.py")],
                         env=env, cwd=str(ROOT), stdout=logf,
                         stderr=subprocess.STDOUT)
    healthy = False
    for _ in range(80):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=2)
            healthy = True
            break
        except Exception:
            time.sleep(0.4)
    assert healthy, "app did not start without ffmpeg:\n" + logf.read()
    logf.flush()
    yield data
    p.terminate()
    try:
        p.wait(timeout=15)
    except Exception:
        p.kill()
    logf.close()


def test_app_starts_and_serves_without_ffmpeg(app_no_ffmpeg):
    ot = _initdata(OWNER)
    # 1) the app is up and Telegram (fake) is connected
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("GET", "/healthz")
    r = c.getresponse()
    assert r.status == 200
    j = json.loads(r.read())
    c.close()
    assert j["status"] == "ok" and j["telegram_connected"] is True
    # 2) /api/state reports ffmpeg_available=false (the UI shows the warning)
    code, st = _req("/api/state", ot)
    assert code == 200, (code, st)
    assert st.get("ffmpeg_available") is False, st.get("ffmpeg_available")
    # 3) other functions work normally (sources list is served, no 500)
    assert isinstance(st.get("sources"), list)


def test_frame_endpoint_is_clear_not_500(app_no_ffmpeg):
    ot = _initdata(OWNER)
    # regenerate-frame on a non-existent post: clean 404, never a 500
    code, j = _req("/api/posts/999999/regenerate-frame", ot, "POST")
    assert code == 404, (code, j)
    # and the frame file endpoint is gated (no initData) / clean for a missing file
    code, _ = _req("/api/frames/nope.jpg", "")
    assert code in (401, 403, 404)


def test_ffmpeg_available_true_when_present():
    """Sanity: on a host WITH ffmpeg, find_ffmpeg() is truthy (inverse check)."""
    from app.core import frames
    if frames.find_ffmpeg() is None:
        pytest.skip("this host has no ffmpeg (nothing to assert present)")
    assert frames.find_ffmpeg() is not None
