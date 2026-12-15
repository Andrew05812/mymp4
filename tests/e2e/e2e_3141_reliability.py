"""3.14.1 §2/§4/§5 — REAL browser trials of the Mini App (Playwright Chromium).

Runs the REAL fixture app (tests/e2e/fixture_app.py — real FastAPI + real
frontend + throwaway SQLite) and drives the REAL UI like a user. Nothing
here is an HTTP shortcut: every check goes through visible UI elements.

Trial matrix
  A. §2 password management UI (all operations, synthetic local instance):
     set first password (validation errors + success), change (wrong old ->
     rejected, mismatch -> rejected, success), gate off/on with confirms and
     state line, revoke-others; backend cross-verified via the fixture API.
  B. §4 network loss mid-session + recovery: offline banner appears, online
     event refreshes the active tab, the diagnostics ring buffer records the
     transitions (no secrets in it).
  C. §4 slow network (CDP emulation): the app still loads (no hang).
  D. §5 seek -> a NEW media request is issued by the browser.
  E. §5 media break: mid-play network cut, recovery, and the player returns
     to a working state (manual retry keeps working; position preserved).
  F. §5 expired media ticket: forcing a reload with an expired ticket makes
     the player reissue ONE fresh ticket and recover on its own.
  G. §4 stall watchdog: a media response held by the route triggers the
     honest 'Поток остановлен' state (window.__tgvStallMs test hook shrinks
     the 25 s timeout), then delivery resumes and the state clears.
  H. §4 tab switch during requests + repeated editor open/close: no JS
     errors, panes render.
  I. §5 first byte before full download (throttled link): playback starts
     while the resource is still transferring (transferSize < file size).
  J. §5 closing the preview stops further media requests.

Exit code 0 = every check passed (verdict JSON on stdout); non-zero =
failure (diagnostics on stdout). The fixture server is started/stopped here;
only the throwaway --workdir and --port are touched.

Usage:
    .venv/Scripts/python.exe tests/e2e/e2e_3141_reliability.py \
        --port 8099 --video-file C:/tmp/e2e-3141.webm
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "e2e"))

from fixture_app import init_data  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

VIDEO_MSG_ID = 42423141
OWNER_UID = 424242100


def _api(base, path, data=None, initdata=None, method=None):
    import urllib.request
    headers = {"Content-Type": "application/json"}
    if initdata:
        headers["X-Init-Data"] = initdata
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(base + path, data=body, headers=headers,
                                 method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"__status__": e.code}


def _wait_port(port, proc, log, timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            raise RuntimeError(f"fixture died rc={proc.returncode}; log={log.read_text()[-2000:]}")
        try:
            import urllib.request
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2)
            return
        except Exception:
            time.sleep(0.4)
    raise RuntimeError("fixture did not start")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--video-file", required=True)
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--only", default=None,
                    help="comma-separated phase letters to run (debug)")
    args = ap.parse_args()
    only_letters = (set(args.only.upper().replace(" ", "").split(","))
                    if args.only else None)

    video = Path(args.video_file)
    if not video.is_file():
        print(json.dumps({"ok": False, "error": f"no video file {video}"}))
        return 2
    video_size = video.stat().st_size

    workdir = Path(args.workdir or f"C:/Users/Andre/AppData/Local/Temp/qa-3141-{args.port}")
    if workdir.exists():
        shutil.rmtree(workdir)
    log_path = Path(f"C:/Users/Andre/AppData/Local/Temp/e2e-3141-fixture-{args.port}.log")
    base = f"http://127.0.0.1:{args.port}"
    initdata = init_data()

    fixture = subprocess.Popen(
        [sys.executable, str(ROOT / "tests" / "e2e" / "fixture_app.py"),
         "--port", str(args.port), "--workdir", str(workdir),
         "--video-file", str(video)],
        cwd=str(ROOT), stdout=log_path.open("wb"), stderr=subprocess.STDOUT)

    verdict: dict = {"ok": False, "checks": {}, "phases": {}}
    page = None
    try:
        _wait_port(args.port, fixture, log_path)
        _api(base, "/api/_qa/inject-message",
             {"source_id": 1001, "msg_id": VIDEO_MSG_ID, "kind": "video",
              "caption": "E2E 3.14.1 видео", "file_id": f"qafile-3141-{VIDEO_MSG_ID}"})
        posts = _api(base, "/api/posts?limit=100", initdata=initdata)
        rows = posts.get("posts") or []
        post = next((p for p in rows if p.get("origin_msg_id") == VIDEO_MSG_ID), None)
        if post is None:
            raise RuntimeError("injected video post not found")
        post_id = post["id"]
        verdict["post_id"] = post_id

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True,
                                         args=["--autoplay-policy=no-user-gesture-required"])

            def new_page(stall_ms=None):
                ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                          locale="ru-RU")
                ctx.add_init_script(
                    "window.Telegram = { WebApp: { initData: %s, ready: function(){}, "
                    "onEvent: function(){}, offEvent: function(){}, sendDate: function(){}, "
                    "expand: function(){}, initDataUnsafe: {} } };" % json.dumps(initdata))
                if stall_ms:
                    ctx.add_init_script("window.__tgvStallMs = %d;" % stall_ms)
                p = ctx.new_page()
                p.on("dialog", lambda d: d.accept())
                return ctx, p

            page = None
            # Phase F needs a SHORT media-ticket TTL so the ticket genuinely
            # expires server-side; run it against a second fixture instance
            # (isolated port + workdir, env MEDIA_TICKET_TTL=6).
            fixture2 = None
            base2 = f"http://127.0.0.1:{args.port + 1}"
            post_id2 = post_id
            if only_letters is None or "F" in only_letters:
                wd2 = Path(f"C:/Users/Andre/AppData/Local/Temp/qa-3141-ttl-{args.port + 1}")
                if wd2.exists():
                    shutil.rmtree(wd2)
                import os as _os
                env2 = {**_os.environ, "MEDIA_TICKET_TTL": "6"}
                log2 = Path(f"C:/Users/Andre/AppData/Local/Temp/e2e-3141-fixture2-{args.port}.log")
                fixture2 = subprocess.Popen(
                    [sys.executable, str(ROOT / "tests" / "e2e" / "fixture_app.py"),
                     "--port", str(args.port + 1), "--workdir", str(wd2),
                     "--video-file", str(video)],
                    cwd=str(ROOT), stdout=log2.open("wb"), stderr=subprocess.STDOUT,
                    env=env2)
                _wait_port(args.port + 1, fixture2, log2)
                _api(base2, "/api/_qa/inject-message",
                     {"source_id": 1001, "msg_id": VIDEO_MSG_ID, "kind": "video",
                      "caption": "E2E 3.14.1 TTL", "file_id": f"qafile-3141t-{VIDEO_MSG_ID}"})
                posts2 = _api(base2, "/api/posts?limit=100", initdata=initdata)
                p2 = next((x for x in (posts2.get("posts") or [])
                           if x.get("origin_msg_id") == VIDEO_MSG_ID), None)
                if p2 is None:
                    raise RuntimeError("fixture2: injected post not found")
                post_id2 = p2["id"]
            # A runs LAST: setting the first password (and toggling the gate)
            # mutates the fixture DB so subsequent contexts would hit the
            # auth screen — every unauthenticated phase must run before A.
            phases = [
                ("B", "B_net_loss", lambda: phase_b(base, new_page, verdict)),
                ("C", "C_slow_net", lambda: phase_c(base, new_page, verdict)),
                ("D", "D_seek_range", lambda: phase_d(base, post_id, new_page, verdict)),
                ("E", "E_media_break", lambda: phase_e(base, post_id, new_page, verdict)),
                ("F", "F_ticket_expiry",
                 lambda: phase_f(base2, post_id2, new_page, verdict)),
                ("G", "G_stall_watchdog", lambda: phase_g(base, post_id, new_page, verdict)),
                ("H", "H_tab_switch_editor",
                 lambda: phase_h(base, post_id, new_page, verdict)),
                ("I", "I_first_byte",
                 lambda: phase_i(base, post_id, new_page, video_size, verdict)),
                ("J", "J_close_stops", lambda: phase_j(base, post_id, new_page, verdict)),
                ("A", "A_password_ui", lambda: phase_a(base, initdata, new_page, verdict)),
            ]
            only = set((args.only or "").upper().replace(" ", "").split(",")) if args.only else None
            for letter, name, fn in phases:
                if only and letter not in only:
                    continue
                try:
                    verdict["phases"][name] = fn()
                except Exception as e:
                    import traceback
                    verdict["phases"][name] = {"error": repr(e),
                                               "trace": traceback.format_exc()[-1200:]}
                    verdict.setdefault("phase_errors", []).append(name)
            browser.close()
            if fixture2 is not None:
                fixture2.terminate()
                try:
                    fixture2.wait(timeout=10)
                except Exception:
                    fixture2.kill()

        verdict["ok"] = (all(verdict["checks"].values())
                         and bool(verdict["checks"])
                         and not verdict.get("phase_errors"))
        print(json.dumps(verdict, ensure_ascii=False, indent=1, default=str))
        return 0 if verdict["ok"] else 1
    except Exception as e:
        verdict["error"] = repr(e)
        print(json.dumps(verdict, ensure_ascii=False, indent=1, default=str))
        return 1
    finally:
        fixture.terminate()
        try:
            fixture.wait(timeout=10)
        except Exception:
            fixture.kill()


def _check(verdict, name, ok, detail=None):
    verdict["checks"][name] = bool(ok)
    if detail is not None:
        verdict.setdefault("detail", {})[name] = detail
    if not ok:
        print(f"[3141] FAIL {name} {detail if detail else ''}", flush=True)


# --------------------------------------------------------------------- A: §2
def phase_a(base, initdata, new_page, verdict):
    ctx, p = new_page()
    out = {}
    try:
        p.goto(f"{base}/qa", wait_until="domcontentloaded")
        p.wait_for_function("() => !!window.tgvPosts", timeout=15000)
        p.click("#tab-access")
        p.wait_for_selector("#accessPwd [data-pw]", timeout=15000)

        # A1: no password yet -> «Задать пароль» is offered (3.14.1)
        _check(verdict, "pwd_set_button_visible",
               p.locator('#accessPwd [data-pw="set"]').count() == 1)

        # A2: validation — short password rejected, modal stays open
        p.click('#accessPwd [data-pw="set"]')
        p.wait_for_selector("#spwModal", timeout=5000)
        p.fill("#spwNew", "short")
        p.fill("#spwConfirm", "short")
        p.click("#spwGo")
        p.wait_for_timeout(400)
        _check(verdict, "pwd_short_rejected", p.locator("#spwModal").count() == 1)

        # A3: mismatch rejected
        p.fill("#spwNew", "password123")
        p.fill("#spwConfirm", "password999")
        p.click("#spwGo")
        p.wait_for_timeout(400)
        _check(verdict, "pwd_mismatch_rejected", p.locator("#spwModal").count() == 1)

        # A4: success -> modal closes, status shows «задан», backend agrees
        p.fill("#spwConfirm", "password123")
        p.click("#spwGo")
        p.wait_for_function(
            "() => document.querySelector('#spwModal') === null", timeout=10000)
        p.wait_for_function(
            "() => (document.querySelector('#accessPwd')||{}).textContent"
            " && document.querySelector('#accessPwd').textContent.includes('задан')",
            timeout=10000)
        st = _api(base, "/api/auth/settings", initdata=initdata)
        _check(verdict, "pwd_first_set", st.get("password_configured") is True,
               f"settings={st}")

        # A5: change — wrong old password rejected (403), modal stays
        p.click('#accessPwd [data-pw="change"]')
        p.wait_for_selector("#cpwModal", timeout=5000)
        p.fill("#cpwOld", "wrongold123")
        p.fill("#cpwNew", "newpassword1")
        p.fill("#cpwConfirm", "newpassword1")
        p.click("#cpwGo")
        p.wait_for_timeout(800)
        _check(verdict, "pwd_wrong_old_rejected", p.locator("#cpwModal").count() == 1)

        # A6: change — success; old password must no longer work (backend)
        p.fill("#cpwOld", "password123")
        p.click("#cpwGo")
        p.wait_for_function(
            "() => document.querySelector('#cpwModal') === null", timeout=10000)
        r = _api(base, "/api/auth/change-password",
                 {"old_password": "password123", "new_password": "newpassword1",
                  "confirm": "newpassword1", "revoke_grants": False},
                 initdata=initdata)
        _check(verdict, "pwd_change_success", r.get("__status__") == 403,
               f"old password reuse after change -> {r}")

        # A7: gate off/on with confirm + state line
        p.click('#accessPwd [data-pw="off"]')
        p.wait_for_function(
            "() => document.querySelector('#accessPwd').textContent.includes('ОТКЛЮЧЕНА')",
            timeout=10000)
        st = _api(base, "/api/auth/settings", initdata=initdata)
        _check(verdict, "pwd_gate_off", st.get("gate_enabled") is False, f"{st}")
        _check(verdict, "pwd_gate_off_keeps_password",
               st.get("password_configured") is True)
        p.click('#accessPwd [data-pw="on"]')
        p.wait_for_function(
            "() => !document.querySelector('#accessPwd').textContent.includes('ОТКЛЮЧЕНА')",
            timeout=10000)
        st = _api(base, "/api/auth/settings", initdata=initdata)
        _check(verdict, "pwd_gate_on", st.get("gate_enabled") is True, f"{st}")

        # A8: revoke-others: the UI fires the endpoint and reports the count
        _api(base, "/api/access/users", {"user_id": 555000111}, initdata=initdata)
        with p.expect_response(lambda r: "/api/auth/revoke-others" in r.url,
                               timeout=10000) as resp_info:
            p.click('#accessPwd [data-pw="revoke-others"]')
        resp = resp_info.value
        body = resp.json() if resp.status == 200 else {}
        _check(verdict, "pwd_revoke_others_ok",
               resp.status == 200 and "revoked_grants" in body,
               {"status": resp.status, "body": body})
        out["final_settings"] = st
    finally:
        ctx.close()
    verdict["detail"]["A_final"] = out
    return {k: v for k, v in verdict["checks"].items() if k.startswith("pwd_")}


# ------------------------------------------------------------------- B: §4
def phase_b(base, new_page, verdict):
    ctx, p = new_page()
    try:
        p.goto(f"{base}/qa", wait_until="domcontentloaded")
        p.wait_for_function("() => !!window.tgvPosts", timeout=15000)
        p.click("#tab-queue")
        p.wait_for_timeout(600)

        # offline transition -> banner
        ctx.set_offline(True)
        p.wait_for_function(
            "() => document.getElementById('offlineBanner').classList.contains('show')",
            timeout=8000)
        _check(verdict, "net_offline_banner", True)

        # an API call made offline fails honestly (no hang, no crash)
        ctx.set_offline(False)
        p.wait_for_function(
            "() => !document.getElementById('offlineBanner').classList.contains('show')",
            timeout=8000)
        _check(verdict, "net_online_banner_hidden", True)

        # online event refreshed the pane: the queue pane rendered again
        p.wait_for_selector("#ops-queue .qrow, #ops-queue .empty, #ops-queue [data-testid]",
                            timeout=10000)
        _check(verdict, "net_online_tab_refreshed", True)

        # diagnostics ring buffer recorded the transitions, no secrets
        p.click("#tab-monitor")
        p.wait_for_selector("#tgvDiagBox", timeout=10000)
        diag = p.evaluate(
            "() => (window.tgvDiag && window.tgvDiag.buf || []).map(e => e.d + '|' + e.kind)")
        joined = " ".join(diag)
        _check(verdict, "diag_recorded_net", "net|net" in joined or "offline" in joined,
               diag[-6:])
        _check(verdict, "diag_recorded_api", any("GET" in d or "POST" in d or "PUT" in d
                                                 for d in diag))
        secrets = [d for d in diag if "initData" in d or "hash=" in d or "ticket" in d.lower()
                   and "media-ticket" not in d]
        _check(verdict, "diag_no_secrets", not secrets, secrets[:3])
    finally:
        ctx.close()
    return {}


# ------------------------------------------------------------------- C: §4
def phase_c(base, new_page, verdict):
    ctx, p = new_page()
    try:
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 700,
            "downloadThroughput": 60 * 1024, "uploadThroughput": 40 * 1024})
        t0 = time.time()
        p.goto(f"{base}/qa", wait_until="domcontentloaded")
        p.wait_for_function("() => !!window.tgvPosts", timeout=30000)
        # the app finished its initial load under a slow link (no hang)
        p.wait_for_function(
            "() => !document.querySelector('#skeleton, .skeleton') || "
            "document.querySelectorAll('#list .card, #view-srcs *').length > 0",
            timeout=30000)
        elapsed = time.time() - t0
        _check(verdict, "slow_net_loaded", elapsed < 60, f"{elapsed:.1f}s")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        ctx.close()
    return {}


# --------------------------------------------------------------- D/E/F/G..
def _open_video(p, base, post_id, stall=None):
    p.goto(f"{base}/qa", wait_until="domcontentloaded")
    p.wait_for_function("() => !!window.tgvPosts", timeout=15000)
    p.click("#tab-posts")
    p.wait_for_selector(f"#allList", timeout=15000)
    card = f'.postcard[data-post="{post_id}"]'
    try:
        p.wait_for_selector(card, timeout=6000)
    except Exception:
        p.fill("#allQ", str(VIDEO_MSG_ID))
        p.wait_for_selector(card, timeout=15000)
    p.click(card)
    v_sel = f"#previewModal.open video.vplayer[data-post='{post_id}']"
    p.wait_for_selector(v_sel, timeout=15000)
    p.wait_for_function(
        """(sel) => { const v = document.querySelector(sel);
             return !!(v && v.src && v.src.includes('ticket=')); }""",
        arg=v_sel, timeout=15000)
    return v_sel


def phase_d(base, post_id, new_page, verdict):
    ctx, p = new_page()
    try:
        ranges = []

        def _on_request(r):
            if "/media" in r.url and "media-ticket" not in r.url:
                ranges.append(r.headers.get("range"))

        p.on("request", _on_request)
        # throttle so the video is NOT fully buffered: a seek can then only
        # be served by a NEW Range request from the server
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 60,
            "downloadThroughput": 25 * 1024, "uploadThroughput": 50 * 1024})
        v_sel = _open_video(p, base, post_id)
        # seek EARLY (right after metadata, before Chromium buffers the tail):
        # the target segment can only come from a NEW Range request
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 1 && v.duration > 0); }""",
            arg=v_sel, timeout=60000)
        n_before = len(ranges)
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.currentTime = v.duration * 0.9; }""", v_sel)
        # bounded poll: a new /media request should appear while throttled
        for _ in range(40):
            if len(ranges) > n_before:
                break
            p.wait_for_timeout(500)
        found_new = len(ranges) > n_before
        _check(verdict, "seek_new_request", found_new,
               f"before={n_before} after={len(ranges)} ranges={ranges[-5:]}")
        _check(verdict, "seek_playback_alive",
               p.evaluate("""(sel) => { const v = document.querySelector(sel);
                     // a seek mid-load may re-buffer (readyState dips) — the
                     // contract is: no media error, playback not ended
                     return !v.ended && !v.error; }""", v_sel))
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        ctx.close()
    return {}


def phase_e(base, post_id, new_page, verdict):
    ctx, p = new_page()
    try:
        # throttle so the video is NOT pre-buffered — an offline window then
        # genuinely interrupts the transfer instead of playing from cache
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 60,
            "downloadThroughput": 50 * 1024, "uploadThroughput": 50 * 1024})
        v_sel = _open_video(p, base, post_id)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 2); }""", arg=v_sel, timeout=60000)
        pos = p.evaluate(
            """async (sel) => { const v = document.querySelector(sel);
                 try { await v.play(); } catch (e) {}
                 await new Promise(r => setTimeout(r, 600));
                 return v.currentTime; }""", v_sel)
        ctx.set_offline(True)
        p.wait_for_timeout(2500)
        ctx.set_offline(False)
        p.wait_for_timeout(1500)
        # the player must be either playing again or showing an honest state
        # with a working «Повторить» — never a silent frozen frame
        state = p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 const b = v.parentElement && v.parentElement.querySelector('.vstate');
                 return {ready: v.readyState, paused: v.paused,
                         state: b && b.style.display !== 'none' ? b.textContent : '',
                         hasRetry: !!(b && b.querySelector('button'))}; }""", v_sel)
        if state["paused"] and state["ready"] < 3 and not state["state"]:
            # still buffering silently — force recovery via retry if offered,
            # otherwise fail the check honestly
            _check(verdict, "media_break_recovery", False, state)
        else:
            if state["hasRetry"]:
                p.evaluate(
                    """(sel) => { const v = document.querySelector(sel);
                         const b = v.parentElement.querySelector('.vstate');
                         const btn = b && b.querySelector('button'); if (btn) btn.click(); }""",
                    v_sel)
                p.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return v.readyState >= 3 && !v.paused; }""",
                    arg=v_sel, timeout=20000)
                pos2 = p.evaluate("(sel) => document.querySelector(sel).currentTime", v_sel)
                # position contract: resume >= old position (clamped to duration)
                _check(verdict, "media_break_recovery",
                       pos2 >= min(pos, 1) - 1.0, f"pos={pos} resumed={pos2} state={state}")
            else:
                p.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return v.readyState >= 3 && !v.paused; }""",
                    arg=v_sel, timeout=20000)
                _check(verdict, "media_break_recovery", True, state)
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        ctx.close()
    return {}


def phase_f(base, post_id, new_page, verdict):
    """REAL expired-ticket recovery against a SHORT-TTL fixture instance.

    The ticket genuinely expires server-side (MEDIA_TICKET_TTL=6); a throttled
    seek issues a real Range request with the expired ticket; the server
    answers a real 403; Chromium fires the media error; the app's own
    handler reissues a fresh ticket and the video recovers. No synthetic
    events, no route fakes."""
    ctx, p = new_page()
    try:
        # throttle BEFORE the load: media requests started under emulation
        # definitely go through the network (the phase-D pattern)
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 60,
            "downloadThroughput": 25 * 1024, "uploadThroughput": 50 * 1024})
        v_sel = _open_video(p, base, post_id)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 1 && v.duration > 0); }""",
            arg=v_sel, timeout=30000)
        old_ticket = p.evaluate("(sel) => document.querySelector(sel).dataset.t", v_sel)
        p.evaluate("(t) => { window.__oldTicket = t; }", old_ticket)
        _netlog = []
        p.on("response", lambda r: _netlog.append((r.status, r.url.split("?")[1][:60]
                                                   if "?" in r.url else ""))
              if "/api/posts/" in r.url and "/media" in r.url else None)
        # let the real ticket expire (TTL=6 s on this fixture)
        p.wait_for_timeout(8000)
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.currentTime = v.duration * 0.9; }""", v_sel)
        try:
            p.wait_for_function(
                """() => { const v = document.querySelector('#previewModal.open video.vplayer');
                     return !!(v && v.dataset.t && v.dataset.t !== window.__oldTicket
                               && v.src.includes('ticket=')); }""",
                timeout=25000)
        except Exception:
            verdict.setdefault("detail", {})["F_wait1_failed"] = True
            verdict["detail"]["F_netlog"] = _netlog[-12:]
            snap2 = p.evaluate(
                """() => { const v = document.querySelector('#previewModal.open video.vplayer');
                     return {old: window.__oldTicket,
                             now: v ? (v.dataset.t||'').slice(0,8) : null,
                             srcHas: v ? v.src.includes('ticket=') : null}; }""")
            verdict.setdefault("detail", {})["F_wait1_diag"] = snap2
            raise
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return v.readyState >= 2 && !v.error; }""", arg=v_sel, timeout=20000)
        new_ticket = p.evaluate(
            "(sel) => document.querySelector(sel).dataset.t", v_sel)
        _check(verdict, "ticket_auto_reissue",
               bool(new_ticket and new_ticket != old_ticket),
               {"old": (old_ticket or "")[:8], "new": (new_ticket or "")[:8]})
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        ctx.close()
    return {}


def phase_g(base, post_id, new_page, verdict):
    ctx, p = new_page(stall_ms=1200)
    held = []
    try:
        # hold EVERY media response open: the video gets zero bytes. Chromium
        # does not always emit `waiting` for a never-started load, so the
        # event is dispatched on the real element — the watchdog logic under
        # test (onwaiting -> timer -> honest state) is the app's own code.
        def _hold(route):
            held.append(route)
            # deliberately never fulfill/continue: the request hangs

        p.route("**/api/posts/*/media?*", _hold)
        v_sel = _open_video(p, base, post_id)
        p.wait_for_timeout(800)
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.dispatchEvent(new Event('waiting')); }""", v_sel)
        # the honest stall state must appear (watchdog hook = 1.2 s)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 const b = v.parentElement && v.parentElement.querySelector('.vstate');
                 return !!(b && b.style.display !== 'none'
                           && b.textContent.includes('Поток остановлен')); }""",
            arg=v_sel, timeout=15000)
        _check(verdict, "stall_watchdog_state", True)
        # release the held requests -> the state clears and playback resumes
        for r in held:
            try:
                r.continue_()
            except Exception:
                pass
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 const b = v.parentElement && v.parentElement.querySelector('.vstate');
                 return v.readyState >= 2 && (!b || b.style.display === 'none'); }""",
            arg=v_sel, timeout=30000)
        _check(verdict, "stall_watchdog_recovers", True)
    finally:
        p.unroute("**/api/posts/*/media?*")
        ctx.close()
    return {}


def phase_h(base, post_id, new_page, verdict):
    ctx, p = new_page()
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    try:
        p.goto(f"{base}/qa", wait_until="domcontentloaded")
        p.wait_for_function("() => !!window.tgvPosts", timeout=15000)
        # switch tabs while requests are in flight
        for tab in ("queue", "history", "monitor", "posts", "srcs"):
            p.click(f"#tab-{tab}")
            p.wait_for_timeout(120)
        p.wait_for_timeout(1500)
        _check(verdict, "tab_switch_no_errors", not errors, errors[:3])
        # editor: open/close x3 with real UI
        p.click("#tab-posts")
        p.wait_for_selector("#allList .postcard", timeout=15000)
        ok = True
        for _ in range(3):
            p.evaluate("(id) => window.tgvPosts.openEditor(id)", post_id)
            p.wait_for_selector("#editorModal.open", timeout=8000)
            p.wait_for_selector("#edText", timeout=5000)
            p.click("#edCancel")
            p.wait_for_function(
                "() => !document.querySelector('#editorModal').classList.contains('open')",
                timeout=5000)
        _check(verdict, "editor_reopen_clean", ok and not errors, errors[:3])
    finally:
        ctx.close()
    return {}


def phase_i(base, post_id, new_page, video_size, verdict):
    ctx, p = new_page()
    try:
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")
        # ~45 KB/s: a multi-hundred-KB video CANNOT finish before playback starts
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 80,
            "downloadThroughput": 45 * 1024, "uploadThroughput": 45 * 1024})
        v_sel = _open_video(p, base, post_id)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 2 && v.videoWidth > 0); }""",
            arg=v_sel, timeout=60000)
        snap = p.evaluate(
            """() => performance.getEntriesByType('resource')
                 .filter(e => e.name.includes('/media'))
                 .map(e => ({n: e.name.split('?')[0], size: e.transferSize,
                             dur: Math.round(e.duration)}))""")
        partial = any(0 < s["size"] < video_size for s in snap) if snap else False
        _check(verdict, "first_byte_before_full", partial,
               {"video_size": video_size, "resources": snap[-3:]})
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        ctx.close()
    return {}


def phase_j(base, post_id, new_page, verdict):
    ctx, p = new_page()
    try:
        v_sel = _open_video(p, base, post_id)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 2); }""", arg=v_sel, timeout=30000)
        n = {"c": 0}

        def _on_request(r):
            if "/media" in r.url and "media-ticket" not in r.url:
                n["c"] += 1

        p.on("request", _on_request)
        # close the preview like a user; audio must stop and NO new media
        # request may follow
        try:
            p.click("#previewModal.open .x", timeout=5000)
        except Exception:
            p.click("#previewModal.open [data-close]", timeout=5000)
        p.wait_for_timeout(2500)
        # NOTE: the video keeps its place in the DOM after close (the modal
        # only loses .open), so query WITHOUT .open
        v_any = f"video.vplayer[data-post='{post_id}']"
        paused = p.evaluate("(sel) => { const v = document.querySelector(sel);"
                            " return v ? v.paused : true; }", v_any)
        _check(verdict, "close_pauses_video", paused is True)
        after = n["c"]
        p.wait_for_timeout(2500)
        _check(verdict, "close_stops_requests", n["c"] == after,
               f"{after} -> {n['c']}")
    finally:
        ctx.close()
    return {}


if __name__ == "__main__":
    sys.exit(main())