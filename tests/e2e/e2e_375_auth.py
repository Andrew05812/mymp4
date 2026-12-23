"""E2E 3.7.5 — hardened release profile, driven through the REAL Mini App UI
(Chromium) against the real FastAPI app + isolated (fake) Telegram transport.

Split (both deterministic):
  * BROWSER  — proves the UI *flow*: which auth screen is shown in each situation
               (set-password / password / not-in-allow-list) and that the
               owner's "Доступ" tab adds a user and revokes them.
  * HTTP     — proves the *access control*: /api/auth/status, /api/auth/verify,
               /api/state and the media endpoint return the right 200/403 for the
               owner, an allowed user, and a revoked user (using signed initData).

Scenarios:
  1. OWNER BOOTSTRAP — owner opens the app, no password set -> set-password form;
     sets it in the UI -> screen dismissed; /api/state is now 200 for the owner.
  2. ALLOW-LIST (UI) — owner's "Доступ" tab adds user 999000 through the UI.
  3. USER AUTH (UI)  — that user sees the PASSWORD form (they are in the list);
     enters the password -> screen dismissed; /api/state 200; media 200.
  4. REVOKE (UI)     — owner revokes the user; the row flips to "revoked".
  5. USER BLOCKED (UI)— the revoked user re-opens -> "not in allow-list" notice.
  6. MEDIA GATE (HTTP)— the same media URL is 200 for the owner and 403 for the
     revoked user (proving media is access-gated end-to-end).

Run (starts the fixture itself):
    .venv/bin/python tests/e2e/e2e_375_auth.py --port 8121
"""
from __future__ import annotations

import argparse
import http.client
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import fixture_app  # signed init_data + constants

OWNER = fixture_app.OWNER_ID
USER = 999000
PASSWORD = "S3cure-Pass-2026"
STEPS: list[dict] = []


def step(name: str, ok: bool, detail: str = "") -> None:
    STEPS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  — {detail}" if detail else ""))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8121)
    ap.add_argument("--workdir", default=str(ROOT / ".qa375a"))
    ap.add_argument("--shots", default=str(ROOT / ".qa375_shots"))
    a = ap.parse_args()
    base = f"http://127.0.0.1:{a.port}"
    port = a.port
    shots = Path(a.shots)
    shots.mkdir(parents=True, exist_ok=True)

    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "fixture_app.py"),
         "--port", str(port), "--workdir", a.workdir, "--auth"],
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
        step("auth-on fixture is up", up)
        if up:
            run(base, port, shots)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()

    passed = sum(1 for s in STEPS if s["ok"])
    (shots / "e2e-375-auth-report.json").write_text(
        json.dumps({"steps": STEPS, "passed": passed, "total": len(STEPS)},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nE2E 3.7.5 auth: {passed}/{len(STEPS)} passed")


def api(port: int, path: str, idata: str, method: str = "GET", body: dict | None = None):
    headers = {"X-Init-Data": idata}
    payload = json.dumps(body) if body is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/json"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request(method, path, body=payload, headers=headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, {}


def _form_shown(page, form_id: str) -> bool:
    return page.evaluate(
        f"""() => {{ const scr = document.getElementById('authScreen');
                     const f = document.getElementById('{form_id}');
                     return scr && scr.classList.contains('show') && f && f.style.display !== 'none'; }}""")


def run(base: str, port: int, shots: Path) -> None:
    from playwright.sync_api import sync_playwright
    owner_idata = fixture_app.init_data(owner_id=OWNER)
    user_idata = fixture_app.init_data(owner_id=USER)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)

        # ---------------- 1. OWNER: bootstrap ----------------
        co = browser.new_context(viewport={"width": 414, "height": 896})
        po = co.new_page()
        po.goto(base + f"/qa?theme=light&initdata={urllib.request.quote(owner_idata)}",
                wait_until="networkidle", timeout=30000)
        po.wait_for_selector("#authScreen.show", timeout=15000)
        step("1. owner sees the SET-PASSWORD form (no password configured)",
             _form_shown(po, "bootForm"))
        po.screenshot(path=str(shots / "01-owner-bootstrap.png"))
        po.fill("#bootPwd", PASSWORD)
        po.fill("#bootPwd2", PASSWORD)
        po.click("#bootSubmit")
        try:
            po.wait_for_function(
                "document.getElementById('authScreen').classList.contains('show') === false",
                timeout=15000)
            step("1. owner bootstrap dismissed the auth screen (UI)", True)
        except Exception:
            step("1. owner bootstrap dismissed the auth screen (UI)", False, "authScreen still shown")
        code, st = api(port, "/api/state", owner_idata)
        step("1. /api/state is 200 for the owner after bootstrap",
             code == 200 and isinstance(st.get("sources"), list), f"code={code}")
        po.screenshot(path=str(shots / "02-owner-authorized.png"))

        # create a post WITH real media (via the QA inject endpoint) for the
        # media-gate checks; the owner is authorized now so the calls succeed
        media_pid = _inject_media_post(port, owner_idata)
        step("setup: a post with real media is available for the media-gate checks",
             media_pid is not None, f"post_id={media_pid}")

        # ---------------- 2. OWNER: add user in the 'Доступ' tab (UI) --------
        # 3.15.3: «Доступ» живёт в меню «Ещё» — открываем его и лишь затем
        # проверяем видимость вкладки владельцу.
        po.click("#tab-more")
        po.wait_for_selector("#tab-access", state="visible", timeout=10000)
        step("2. the 'Доступ' tab is visible to the owner", po.is_visible("#tab-access"))
        po.click("#tab-access")
        po.wait_for_selector("#ops-access:not([hidden])", timeout=10000)
        po.fill("#accessAddId", str(USER))
        po.click("#accessAddBtn")
        try:
            po.wait_for_function(
                f"[...document.querySelectorAll('#accessList .accrow')].some(r => r.dataset.uid == {USER})",
                timeout=10000)
            added_ui = True
        except Exception:
            added_ui = False
            code, j = api(port, "/api/access/users", owner_idata, "POST", {"user_id": USER})
            step("2. user added (API fallback)", code == 200, f"code={code} {j}")
        if added_ui:
            step("2. owner added the user via the UI (shown in the list)", True)
        po.wait_for_timeout(400)
        po.screenshot(path=str(shots / "03-owner-access-tab.png"))

        # the user can now authenticate: they are in the allow-list and await
        # their first login (checking state issues NO grant -- no side effect)
        code, j = api(port, "/api/auth/status", user_idata)
        step("2. the in-list user is 'awaiting first login' (can now authenticate)",
             code == 200 and j.get("state") == "awaiting_first_login",
             f"state={j.get('state')}")
        co.close()

        # ---------------- 3. USER: authenticates in the UI -------------------
        cu = browser.new_context(viewport={"width": 414, "height": 896})
        pu = cu.new_page()
        pu.goto(base + f"/qa?theme=light&initdata={urllib.request.quote(user_idata)}",
                wait_until="networkidle", timeout=30000)
        pu.wait_for_selector("#authScreen.show", timeout=15000)
        step("3. in-list user sees the PASSWORD form (not bootstrap/notice)",
             _form_shown(pu, "verifyForm"))
        pu.screenshot(path=str(shots / "04-user-password-form.png"))
        # media is blocked for a user WITHOUT a grant (before they verify)
        media_pre = _media_status(port, user_idata, media_pid) if media_pid else -1
        step("3. media is BLOCKED before the user verifies (no grant)",
             media_pre in (401, 403), f"code={media_pre}")
        pu.fill("#authPwd", PASSWORD)
        pu.click("#authSubmit")
        try:
            pu.wait_for_function(
                "document.getElementById('authScreen').classList.contains('show') === false",
                timeout=15000)
            step("3. user authorized in the UI after entering the password", True)
        except Exception:
            step("3. user authorized in the UI after entering the password", False)
        code, st = api(port, "/api/state", user_idata)
        step("3. /api/state is 200 for the authorized user (same catalog)",
             code == 200 and isinstance(st.get("sources"), list), f"code={code}")
        media_post = _media_status(port, user_idata, media_pid) if media_pid else -1
        step("3. media is 200 for the authorized user", media_post == 200, f"code={media_post}")
        pu.screenshot(path=str(shots / "05-user-authorized.png"))
        cu.close()

        # ---------------- 4. OWNER: revoke the user (UI) ---------------------
        co = browser.new_context(viewport={"width": 414, "height": 896})
        po = co.new_page()
        po.on("dialog", lambda d: d.accept())  # the revoke prompt()
        po.goto(base + f"/qa?theme=light&initdata={urllib.request.quote(owner_idata)}",
                wait_until="networkidle", timeout=30000)
        po.click("#tab-more")
        po.wait_for_selector("#tab-access", state="visible", timeout=10000)
        po.click("#tab-access")
        po.wait_for_selector(
            f"#accessList .accrow[data-uid='{USER}']", timeout=10000)
        try:
            po.click(f"#accessList .accrow[data-uid='{USER}'] [data-ac='revoke']", timeout=5000)
            po.wait_for_function(
                f"document.querySelector('#accessList .accrow[data-uid='{USER}']') "
                f"&& document.querySelector('#accessList .accrow[data-uid='{USER}'] .abadge') "
                f".classList.contains('revoked')", timeout=10000)
            revoked_ui = True
        except Exception:
            revoked_ui = False
            code, j = api(port, f"/api/access/users/{USER}/revoke", owner_idata, "POST",
                          {"reason": "qa"})
            step("4. user revoked (API fallback)", code == 200, f"code={code} {j}")
        if revoked_ui:
            step("4. owner revoked the user via the UI (row shows 'revoked')", True)
        po.screenshot(path=str(shots / "06-owner-revoked.png"))
        co.close()

        # ---------------- 5. USER (fresh): now blocked -----------------------
        cb = browser.new_context(viewport={"width": 414, "height": 896})
        pb = cb.new_page()
        pb.goto(base + f"/qa?theme=light&initdata={urllib.request.quote(user_idata)}",
                wait_until="networkidle", timeout=30000)
        pb.wait_for_selector("#authScreen.show", timeout=15000)
        step("5. revoked user sees the 'not in allow-list' NOTICE (no catalog)",
             _form_shown(pb, "noticeForm"))
        code, st = api(port, "/api/state", user_idata)
        step("5. /api/state is 403 for the revoked user", code == 403, f"code={code}")
        media_rev = _media_status(port, user_idata, media_pid) if media_pid else -1
        step("5. media is 403 for the revoked user", media_rev in (401, 403),
             f"code={media_rev}")
        pb.screenshot(path=str(shots / "07-user-blocked.png"))
        cb.close()
        browser.close()

        # ---------------- 6. MEDIA GATE for the owner (still 200) ------------
        media_owner = _media_status(port, owner_idata, media_pid) if media_pid else -1
        step("6. the same media is still 200 for the owner", media_owner == 200,
             f"code={media_owner}")


def _inject_media_post(port: int, owner_idata: str) -> int | None:
    """Create (via the QA-only inject endpoint) a PHOTO post with a real file_id
    so the media endpoint can serve a genuine (fake-client) PNG. Returns its id."""
    api(port, "/api/_qa/inject-message", owner_idata, "POST",
        {"source_id": 1001, "msg_id": 777001, "kind": "photo",
         "file_id": "qa-media-375", "caption": "QA media"})
    code, pj = api(port, "/api/posts?source_id=1001&limit=50", owner_idata)
    if code != 200:
        return None
    for p in (pj.get("posts") or []):
        items = p.get("items") or []
        if items and items[0].get("file_id") == "qa-media-375":
            return p["id"]
    return None


def _media_status(port: int, idata: str, pid: int) -> int:
    """GET the media of a known post: 200 for an authorized user (the fixture
    serves a real PNG), 403 for an unauthorized one (the access gate)."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("GET", f"/api/posts/{pid}/media?pos=1", headers={"X-Init-Data": idata})
    r = c.getresponse()
    r.read()
    code = r.status
    c.close()
    return code


if __name__ == "__main__":
    main()
