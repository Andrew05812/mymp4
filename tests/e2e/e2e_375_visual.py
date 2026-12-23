"""E2E 3.7.5 — UI/UX visual audit (both roles, 7 viewports).

Auth is set up over HTTP (owner bootstraps + authorizes a second user) so the
browser can drop straight into the authorized app; the point here is LAYOUT
across widths, not the auth flow (covered by e2e_375_auth.py).

Captures, for BOTH the owner and a regular authorized user, at
320/375/414/768/1024/1280/1920 px:
  * the main "Источники" feed;
  * (owner only) the "Доступ" (access management) tab.

Screenshots -> .qa375_visual/.  Run:
    .venv/bin/python tests/e2e/e2e_375_visual.py --port 8131
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import fixture_app  # signed init_data + constants
from e2e_375_auth import api  # reuse the signed-initData helper

OWNER = fixture_app.OWNER_ID
USER = 999000
PASSWORD = "S3cure-Pass-2026"
WIDTHS = [320, 375, 414, 768, 1024, 1280, 1920]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8131)
    ap.add_argument("--workdir", default=str(ROOT / ".qa375v"))
    ap.add_argument("--shots", default=str(ROOT / ".qa375_visual"))
    a = ap.parse_args()
    base = f"http://127.0.0.1:{a.port}"
    shots = Path(a.shots)
    shots.mkdir(parents=True, exist_ok=True)
    owner_idata = fixture_app.init_data(owner_id=OWNER)
    user_idata = fixture_app.init_data(owner_id=USER)

    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "fixture_app.py"),
         "--port", str(a.port), "--workdir", a.workdir, "--auth"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(80):
            try:
                urllib.request.urlopen(base + "/healthz", timeout=2)
                up = True
                break
            except Exception:
                time.sleep(0.4)
        print("fixture up:", up)
        if not up:
            return
        # auth setup over HTTP (fast): owner bootstrap, authorize user, user login
        api(a.port, "/api/auth/set-password", owner_idata, "POST", {"password": PASSWORD})
        api(a.port, "/api/auth/verify", owner_idata, "POST", {"password": PASSWORD})
        api(a.port, "/api/access/users", owner_idata, "POST", {"user_id": USER})
        api(a.port, "/api/auth/verify", user_idata, "POST", {"password": PASSWORD})
        ok = api(a.port, "/api/state", user_idata)
        print("user authorized:", ok[0] == 200)
        capture(base, shots, owner_idata, user_idata)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()


def capture(base, shots, owner_idata, user_idata) -> None:
    from playwright.sync_api import sync_playwright
    roles = [("owner", owner_idata), ("user", user_idata)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for role, idata in roles:
            ctx = browser.new_context(viewport={"width": WIDTHS[2], "height": 896})
            page = ctx.new_page()
            page.goto(base + f"/qa?theme=light&initdata={urllib.request.quote(idata)}",
                      wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(400)
            for w in WIDTHS:
                page.set_viewport_size({"width": w, "height": 896})
                page.wait_for_timeout(150)
                page.screenshot(path=str(shots / f"{role}-main-{w}.png"))
            # owner-only: the access tab
            if role == "owner":
                page.set_viewport_size({"width": 414, "height": 896})
                page.click("#tab-more"); page.click("#tab-access")
                page.wait_for_selector("#ops-access:not([hidden])", timeout=8000)
                page.wait_for_timeout(500)
                for w in WIDTHS:
                    page.set_viewport_size({"width": w, "height": 896})
                    page.wait_for_timeout(150)
                    page.screenshot(path=str(shots / f"owner-access-{w}.png"))
            ctx.close()
        browser.close()
    n = len(list(shots.glob("*.png")))
    (shots / "visual-375-report.json").write_text(
        json.dumps({"roles": ["owner", "user"], "widths": WIDTHS, "screens": n},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"visual audit: {n} screenshots in {shots}")


if __name__ == "__main__":
    main()
