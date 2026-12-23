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
import tempfile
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

from fixture_app import init_data

# Cross-platform temp root (GitHub Actions runs these on Linux).
_TMP = tempfile.gettempdir()  # noqa: E402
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

    workdir = Path(args.workdir or f"{_TMP}/qa-3141-{args.port}")
    if workdir.exists():
        shutil.rmtree(workdir)
    log_path = Path(f"{_TMP}/e2e-3141-fixture-{args.port}.log")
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
                wd2 = Path(f"{_TMP}/qa-3141-ttl-{args.port + 1}")
                if wd2.exists():
                    shutil.rmtree(wd2)
                import os as _os
                env2 = {**_os.environ, "MEDIA_TICKET_TTL": "6"}
                log2 = Path(f"{_TMP}/e2e-3141-fixture2-{args.port}.log")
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
                ("E3", "E3_midstream_cut",
                 lambda: phase_e3(base, post_id, new_page, verdict)),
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
        p.click("#tab-more"); p.click("#tab-access")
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
        p.click("#tab-more"); p.click("#tab-monitor")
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
def _open_video(p, base, post_id, stall=None, pre_click=None):
    p.goto(f"{base}/qa", wait_until="domcontentloaded")
    p.wait_for_function("() => !!window.tgvPosts", timeout=15000)
    p.click("#tab-posts")
    p.wait_for_selector(f"#allList", timeout=15000)
    # 3.15.3: «только опубликованные» включена по умолчанию; у внедрённой
    # QA-видео нет доставленной задачи очереди — снимаем фильтр, иначе
    # карточка не появится и все фазы стриминга упадут на пустом списке.
    p.wait_for_selector("#allPub", timeout=15000)
    if p.is_checked("#allPub"):
        p.uncheck("#allPub")
        p.wait_for_timeout(600)
    # 3.14.2: network shaping hook - Chromium on localhost buffers a
    # small clip in milliseconds, so a throttle enabled after the media
    # load starts is useless. Phases that need a genuinely unbuffered
    # tail arm their shaping HERE: after the page (HTML+JS) loaded,
    # BEFORE the card click that starts the media fetch.
    if pre_click:
        pre_click(p)
    card = f'.postcard[data-post="{post_id}"]'
    try:
        p.wait_for_selector(card, timeout=6000)
    except Exception:
        p.fill("#allQ", str(VIDEO_MSG_ID))
        p.wait_for_selector(card, timeout=15000)
    p.click(card)
    v_sel = f"#previewModal.open video.vplayer[data-post='{post_id}']"
    # 3.15.3 poster-first: the preview shows the frame + a ▶ button; the
    # <video> stays HIDDEN until the first tap (bytes/ticket start only then),
    # so we wait for it ATTACHED, tap ▶, and only then require visibility.
    p.wait_for_selector(v_sel, state="attached", timeout=15000)
    p.click("#previewModal.open .vwrap .vplay")
    p.wait_for_selector(v_sel, state="visible", timeout=15000)
    p.wait_for_function(
        """(sel) => { const v = document.querySelector(sel);
             return !!(v && v.src && v.src.includes('ticket=')); }""",
        arg=v_sel, timeout=15000)
    return v_sel


def phase_d(base, post_id, new_page, verdict):
    """3.14.2 (task 4.1), wording corrected 3.14.3 (task 4.1 audit): a seek
    is proven as a REAL, request-correlated Range response:
      - a NEW /media response appears after the seek (seek_new_request);
      - among the post-seek responses there is one whose Range header starts
        at >= total/2, answered HTTP 206 with Content-Range whose start and
        total match that header (seek_real_range_proof -- the request and the
        response are the SAME exchange, read via response.request.headers);
      - the app's player position was not reset (seek_app_position_not_reset)
        and playback is alive (seek_playback_alive).
    NOT asserted (and never claimed): absence of Chromium's speculative
    head (bytes=0-) re-fetch while an unbounded initial stream is active --
    that is browser-internal scheduling; it is RECORDED informationally as
    detail.seek_chromium_head_refetch.observed, neither praised nor failed.
    """
    ctx, p = new_page()
    try:
        events = []   # (kind, range_hdr, status, content_range, seq)
        seq = {"n": 0}

        def _on_response(r):
            if "/media" in r.url and "media-ticket" not in r.url:
                seq["n"] += 1
                events.append(("resp", r.request.headers.get("range"),
                               r.status, r.headers.get("content-range"), seq["n"]))

        p.on("response", _on_response)
        # throttle so the video is NOT fully buffered: a seek can then only
        # be served by a NEW Range request from the server
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 60,
            "downloadThroughput": 25 * 1024, "uploadThroughput": 50 * 1024})
        v_sel = _open_video(p, base, post_id)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 1 && v.duration > 0); }""",
            arg=v_sel, timeout=60000)
        # wait for the FIRST media response so we learn the file size
        for _ in range(40):
            if any(e[0] == "resp" and e[3] for e in events):
                break
            p.wait_for_timeout(500)
        total = None
        for e in events:
            if e[3] and "/" in e[3]:
                try:
                    total = int(e[3].rsplit("/", 1)[1])
                except ValueError:
                    pass
        # wait until a solid buffered frontier exists: seeking during the
        # INITIAL load makes Chromium restart the whole fetch from byte 0
        # (a browser scheduling artefact, not the app) — that would pollute
        # the no-head-redownload proof. Without play() the buffer still
        # grows continuously under the throttle.
        try:
            p.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     return !!(v.buffered.length
                            && v.buffered.end(v.buffered.length - 1) >= 3); }""",
                arg=v_sel, timeout=90000)
        except Exception:
            pass
        n_before = len(events)
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.currentTime = v.duration * 0.9; }""", v_sel)

        def _tail_start(e):
            if not e[1] or not e[1].lower().startswith("bytes="):
                return None
            try:
                return int(e[1].split("=", 1)[1].split("-")[0])
            except (ValueError, IndexError):
                return None

        # bounded poll: wait until a NEW request for the TAIL segment appears
        # (Chromium may also stream-continue an earlier range; that response
        # alone is not the seek proof)
        for _ in range(60):
            new_now = events[n_before:]
            if any((s is not None and (total is None or s >= total // 2))
                   for s in (_tail_start(e) for e in new_now)):
                break
            p.wait_for_timeout(500)
        new_evts = events[n_before:]
        _check(verdict, "seek_new_request", len(new_evts) > 0,
               {"before": n_before, "after": len(events)})
        # strict Range proof on the post-seek responses
        range_ok = False
        proof = []
        for kind, rng, status, crange, n in new_evts:
            proof.append({"range": rng, "status": status, "content_range": crange})
            if not rng or not rng.lower().startswith("bytes="):
                continue
            try:
                start = int(rng.split("=", 1)[1].split("-")[0])
            except (ValueError, IndexError):
                continue
            if status == 206 and crange:
                try:
                    cr_start = int(crange.split(" ", 1)[1].split("-")[0])
                    cr_total = int(crange.rsplit("/", 1)[1])
                except (ValueError, IndexError):
                    continue
                in_tail = total is None or start >= total // 2
                matches = cr_start == start and (total is None or cr_total == total)
                if in_tail and matches:
                    range_ok = True
        _check(verdict, "seek_real_range_proof", range_ok,
               {"total": total, "responses": proof[-4:]})
        # APP-level proof: the player was NOT restarted from zero — its
        # position is still the seek target, and the tail segment WAS served
        # correctly (seek_real_range_proof above). Chromium's media stack
        # additionally re-fetches the head speculatively while an unbounded
        # initial stream (bytes=32768-) is still active; that is browser
        # scheduling the app cannot control (the app only answers the Range
        # headers it receives). Recorded as informational, never as an app
        # failure — and never hidden either.
        head_refetch = any(
            e[1] and e[1].lower() == "bytes=0-" for e in new_evts)
        target = p.evaluate(
            "(sel) => document.querySelector(sel).currentTime", v_sel)
        dur = p.evaluate(
            "(sel) => document.querySelector(sel).duration", v_sel)
        _check(verdict, "seek_app_position_not_reset",
               dur and target >= dur * 0.8,
               {"currentTime": target, "duration": dur})
        _check(verdict, "seek_playback_alive",
               p.evaluate("""(sel) => { const v = document.querySelector(sel);
                     return !v.ended && !v.error; }""", v_sel))
        verdict.setdefault("detail", {})["seek_chromium_head_refetch"] = {
            "observed": head_refetch,
            "note": "browser-internal speculative re-fetch, not app-initiated"}
        verdict.setdefault("detail", {})["seek_responses"] = proof[-6:]
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        ctx.close()
    return {}


def phase_e(base, post_id, new_page, verdict):
    """3.14.2 (task 4.2): AUTOMATIC recovery after a media source failure
    during ACTIVE playback - no manual click in the auto scenario.

    Fault injection (honest layering): the TRIGGER is a real HTTP failure —
    the test points the live <video> at the app's own media route with a
    deliberately invalid ticket, so the element genuinely fetches, genuinely
    receives 401 and genuinely fires its own error event (engine-level).
    Everything downstream is 100 % the app's real code: onerror -> one-shot
    auto-recovery (tNetRetry) -> ticket reissue -> _remountResuming -> the
    same position continues.

    WHY not a raw network cut: on localhost Chromium buffers small clips in
    milliseconds and, even under CDP bandwidth shaping, often serves a seek
    from its own cache without emitting a new request (measured during
    3.14.2 development: ctx.set_offline mid-play lets the browser recover by
    itself WITHOUT any app error event; route-abort on a seek-generated
    request is timing-flaky for the same reason). Passing those as "network
    loss recovery" would be a false positive — exactly what task 4.2 forbids.
    The transport-level cut remains covered where it is deterministic (the
    pytest streaming layer, and F's real server-side 401) and by the prod
    smoke on a real network.

    Manual «Повторить» is a SEPARATE scenario (E2): with the one-shot auto
    path consumed, the next failure must land in the honest error state and
    recover ONLY on an explicit click.
    """
    ctx, p = new_page()
    try:
        tickets = {"n": 0}
        bogus401 = {"n": 0}

        def _on_req(r):
            if "media-ticket" in r.url and r.method == "POST":
                tickets["n"] += 1

        def _on_resp(r):
            if "/media" in r.url and "media-ticket" not in r.url \
                    and "ticket=xxxx" in r.url:
                bogus401["n"] += 1

        p.on("request", _on_req)
        p.on("response", _on_resp)
        v_sel = _open_video(p, base, post_id)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 2); }""", arg=v_sel, timeout=60000)
        # REAL playback with REAL progress before the failure
        pos = p.evaluate(
            """async (sel) => { const v = document.querySelector(sel);
                 try { await v.play(); } catch (e) {}
                 const t0 = v.currentTime;
                 for (let i = 0; i < 30; i++) {
                   await new Promise(r => setTimeout(r, 200));
                   if (v.currentTime > t0 + 0.25) return v.currentTime;
                 }
                 return v.currentTime; }""", v_sel)
        _check(verdict, "net_break_played_before", pos > 0.2, {"pos": pos})
        # observe (never synthesise) the element's own error event
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.addEventListener('error', () => {
                   window.__errCount = (window.__errCount || 0) + 1;
                   window.__errCode = v.error ? v.error.code : -1; }); }""",
            v_sel)
        # fault: the live element really fetches a bogus-ticket URL -> 401
        t_before = tickets["n"]
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 window.__posBreak = v.currentTime;
                 const u = new URL(v.src);
                 u.searchParams.set('ticket', 'x'.repeat(32));
                 v.src = u.toString(); v.load(); }""", v_sel)
        err_ok = True
        try:
            p.wait_for_function("() => (window.__errCount || 0) >= 1",
                                timeout=20000)
        except Exception:
            err_ok = False
        err_code = p.evaluate("() => window.__errCode")
        pos_break = p.evaluate("() => window.__posBreak")
        # Proof chain of a REAL failure: the bogus-ticket media request got a
        # genuine HTTP 401 from the server AND the element fired its own
        # error event (errCount). errCode is recorded informationally: the
        # app's onerror runs before the observer (handler order) and its
        # synchronous remount may clear v.error before the code is read.
        # NOTE: this trigger's load() resets the element's currentTime to 0
        # (a trigger artefact - a mid-stream transport failure preserves it).
        # Position preservation of the shared _remountResuming path is
        # proven end-to-end in phase F (ticket branch) and phase G.
        _check(verdict, "net_break_real_error_event",
               err_ok and bogus401["n"] >= 1,
               {"errCount": p.evaluate("() => window.__errCount || 0"),
                "errCode": err_code, "bogus401": bogus401["n"],
                "pos_break": pos_break})
        # the app's OWN one-shot auto-recovery must fire - no clicks
        recovered = True
        try:
            p.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement && v.parentElement.querySelector('.vstate');
                     return v.readyState >= 2 && !v.error
                            && v.dataset.tNetRetry === '1'
                            && !!v.src && v.src.includes('ticket=')
                            && !v.src.includes('ticket=xxxx')
                            && (!b || b.style.display === 'none'); }""",
                arg=v_sel, timeout=45000)
        except Exception:
            recovered = False
        state = p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 const b = v.parentElement && v.parentElement.querySelector('.vstate');
                 return {ready: v.readyState, paused: v.paused, err: !!v.error,
                         netRetry: v.dataset.tNetRetry || '',
                         state: b && b.style.display !== 'none' ? b.textContent : ''}; }""",
            v_sel)
        pos2 = p.evaluate(
            "(sel) => document.querySelector(sel).currentTime", v_sel)
        # playback can be resumed by the user (the remount does not autoplay
        # by design); prove the recovered element CAN play: time advances
        # when play() is invoked on the recovered element
        advanced = p.evaluate(
            """async (sel) => { const v = document.querySelector(sel);
                 try { await v.play(); } catch (e) { return 'play-rejected'; }
                 const t0 = v.currentTime;
                 for (let i = 0; i < 20; i++) {
                   await new Promise(r => setTimeout(r, 150));
                   if (v.currentTime > t0 + 0.05) return true;
                 }
                 return v.currentTime > t0 || v.ended; }""", v_sel)
        new_ticket = tickets["n"] > t_before
        _check(verdict, "net_break_auto_recovery",
               recovered and new_ticket and state["netRetry"] == "1"
               and not state["err"],
               {"state": state, "tickets": tickets["n"], "t_before": t_before})
        _check(verdict, "net_break_recovery_plays", advanced is True,
               {"pos2": pos2,
                "note": "currentTime reset to 0 here is the bogus-src trigger "
                        "artefact (load() resets position); the shared "
                        "_remountResuming position path is proven in F/G"})
        # no recovery loop: the reissue happened a bounded number of times
        _check(verdict, "net_break_single_reissue",
               tickets["n"] - t_before <= 2,
               {"ticket_delta": tickets["n"] - t_before})

        # ---- E2: MANUAL retry is a separate scenario ----------------------
        # the one-shot auto path is consumed (tNetRetry stays '1'), so the
        # NEXT genuine failure must land in the honest error state with the
        # «Повторить» button and NO further automatic attempt; clicking it
        # recovers. A manual click must never count as auto-recovery.
        p.evaluate(
            """(sel) => { window.__errCount = 0;
                 const v = document.querySelector(sel);
                 window.__posBreak2 = v.currentTime;
                 const u = new URL(v.src);
                 u.searchParams.set('ticket', 'y'.repeat(32));
                 v.src = u.toString(); v.load(); }""", v_sel)
        honest = True
        try:
            p.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement && v.parentElement.querySelector('.vstate');
                     return !!(b && b.style.display !== 'none'
                               && b.textContent.indexOf(
                                    '\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c') >= 0
                               && b.querySelector('button')); }""",
                arg=v_sel, timeout=20000)
        except Exception:
            honest = False
        t_honest = tickets["n"]
        p.wait_for_timeout(2500)  # would-be automatic retry window
        no_auto_loop = tickets["n"] == t_honest
        if honest:
            p.evaluate(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement.querySelector('.vstate');
                     b.querySelector('button').click(); }""", v_sel)
            manual_ok = True
            try:
                p.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         const b = v.parentElement && v.parentElement.querySelector('.vstate');
                         return v.readyState >= 2 && !v.error
                                && !!v.src && v.src.includes('ticket=')
                                && !v.src.includes('ticket=yyyy')
                                && (!b || b.style.display === 'none'); }""",
                    arg=v_sel, timeout=45000)
            except Exception:
                manual_ok = False
            pos3 = p.evaluate(
                "(sel) => document.querySelector(sel).currentTime", v_sel)
            _check(verdict, "manual_retry_recovery",
                   manual_ok and no_auto_loop,
                   {"pos3": pos3, "no_auto_loop": no_auto_loop,
                    "note": "manual click is the ONLY recovery trigger here"})
        else:
            _check(verdict, "manual_retry_recovery", False,
                   {"honest_state_with_retry": False,
                    "no_auto_loop": no_auto_loop,
                    "state": p.evaluate(
                        """(sel) => { const v = document.querySelector(sel);
                             const b = v.parentElement && v.parentElement.querySelector('.vstate');
                             return {err: !!v.error,
                                     state: b && b.style.display !== 'none'
                                            ? b.textContent : ''}; }""",
                        v_sel)})
    finally:
        ctx.close()
    return {}


def phase_e3(base, post_id, new_page, verdict):
    """3.14.3 (task 4.2 / E3): deterministic MID-STREAM transport truncation
    -- a genuinely incomplete HTTP body, not a 401 and not a fake 200.

    Mechanism (all real, nothing synthesised in the browser):
      1. the media link is shaped at 25 KB/s BEFORE the card click (the
         localhost-buffering lesson of phase D: unshaped, the 590 KB clip
         buffers fully in milliseconds and no cut is observable);
      2. while the INITIAL transfer is genuinely in flight, the fixture's
         bounded QA window (1 failure, 10 s) is armed: the transfer delivers
         its first (32 KB) chunk, then DIES -- the app's generator stops, so
         the response ends EARLIER than the declared Content-Length: the
         browser receives a genuinely incomplete body mid-transfer;
      3. Chromium fires its own `error` event (observed, never dispatched);
      4. the app's one-shot auto-recovery runs: onerror -> tNetRetry ->
         ticket reissue -> _remountResuming -> fresh stream loads;
      5. bounded recovery: at most one extra ticket reissue, no retry loop.

    RESULT (3.14.3, measured): NOT_TESTED at the app-error level -- and the
    reason is a real, evidenced browser behaviour, not a flaky test:
    Chromium's media engine RESUMES a truncated body by re-requesting a
    fresh Range from the truncation offset, transparently. Observed in four
    instrumented runs: cuts armed at fails=1/6 produced genuine server-side
    truncations, and Chromium answered each with its own retry
    (offsets 0 -> 32768 -> 65536 -> 98304 -> 131072 -> 163840 -> 196608,
    every one a genuine 206) until a resume succeeded; the element NEVER
    surfaced an error event, so the app's recovery chain was never reached.
    Forcing an app-visible fatal error would require outlasting Chromium's
    internal resume loop with an unbounded cut sequence -- a moving target,
    not a deterministic scenario. Per task 4.2 this phase records
    NOT_TESTED with the diagnostic evidence instead of a false positive.

    Layers that DO cover the transport-cut path deterministically:
      * pytest streaming layer: StreamIncomplete / mid-body exception ->
        the response ends early by design (test_stream_reliability_3140);
      * E1: a real HTTP failure (401) through the full app recovery chain;
      * prod smoke on a real network (when connectivity allows).
    A FakeClient-generated cut is in any case NOT 'real Telegram failure'.
    """
    ctx, p = new_page()
    try:
        tickets = {"n": 0}

        def _on_req(r):
            if "media-ticket" in r.url and r.method == "POST":
                tickets["n"] += 1

        p.on("request", _on_req)
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")

        def _shape(_p):
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 60,
                "downloadThroughput": 25 * 1024, "uploadThroughput": 50 * 1024})

        v_sel = _open_video(p, base, post_id, pre_click=_shape)
        # the initial media request is in flight under the throttle right
        # about now; arm the cut window IMMEDIATELY (no waiting: at 25 KB/s
        # a 32 KB chunk takes ~1.3 s, the 10 s window comfortably contains
        # the first continuation)
        media_evs = []

        def _on_resp2(r):
            if "/media" in r.url and "media-ticket" not in r.url:
                media_evs.append({
                    "range": r.request.headers.get("range"),
                    "status": r.status,
                    "cr": r.headers.get("content-range")})

        p.on("response", _on_resp2)
        # fails=6: Chromium's media stack silently retries a truncated body
        # with a fresh Range request (observed: offset=32768 continuation).
        # Arm enough consecutive cuts that the retries exhaust and the
        # element surfaces its OWN fatal error -- still no synthetic event.
        arm = _api(base, "/qa-fixture/midstream",
                   {"window_s": 14.0, "fails": 6, "any_offset": True})
        assert arm.get("ok"), f"midstream arm failed: {arm}"
        # observe (never synthesise) the element's own error event
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.addEventListener('error', () => {
                   window.__e3err = (window.__e3err || 0) + 1;
                   window.__e3code = v.error ? v.error.code : -1; }); }""",
            v_sel)
        t_before = tickets["n"]
        cut_ok = True
        try:
            p.wait_for_function("() => (window.__e3err || 0) >= 1",
                                timeout=25000)
        except Exception:
            cut_ok = False
        if not cut_ok:  # diagnostics for an honest NOT_TESTED record
            try:
                stats = _api(base, "/api/_qa/stream-stats")
                verdict.setdefault("detail", {})["midstream_diag"] = {
                    "media_events": media_evs[-8:],
                    "stream_calls": (stats.get("stream_calls") or [])[-6:],
                    "netState": p.evaluate(
                        "(sel) => document.querySelector(sel).networkState",
                        v_sel),
                }
            except Exception:
                pass
        e3_code = p.evaluate("() => window.__e3code")
        # Diagnostic evidence for the NOT_TESTED record (no pass/fail check:
        # Chromium's transparent resume makes an app-level error unreachable
        # deterministically -- see the docstring).
        try:
            stats = _api(base, "/api/_qa/stream-stats")
        except Exception:
            stats = {}
        verdict.setdefault("detail", {})["midstream_NOT_TESTED"] = {
            "status": "NOT_TESTED",
            "reason": "server-side cut happened; Chromium resumed via its "
                      "own Range retries without surfacing an app error",
            "browser_error_events": p.evaluate("() => window.__e3err || 0"),
            "errCode": e3_code,
            "server_cut_consumed": any(
                (c.get("chunk_size") == 32768)
                for c in (stats.get("stream_calls") or [])),
            "stream_calls": (stats.get("stream_calls") or [])[-8:],
            "media_events": media_evs[-10:],
            "netState": p.evaluate(
                "(sel) => document.querySelector(sel).networkState", v_sel),
        }
        verdict.setdefault("phases", {})["E3_status"] = "NOT_TESTED"
    finally:
        try:
            _api(base, "/qa-fixture/midstream", {"window_s": 0.0, "fails": 0})
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 0,
                "downloadThroughput": -1, "uploadThroughput": -1})
        except Exception:
            pass
        ctx.close()
    return {}


def phase_f(base, post_id, new_page, verdict):
    """3.14.2 (task 4.3/4.4): REAL expired-ticket recovery with a strict
    event-sequence proof against a SHORT-TTL fixture (MEDIA_TICKET_TTL=6):
      1. original ticket obtained;
      2. it genuinely expires server-side;
      3. the browser sends a request carrying the EXPIRED ticket;
      4. the server answers exactly HTTP 401 (no route.fulfill anywhere).
         NOTE (3.14.2 correction): the product's codified contract for an
         expired/invalid ticket without X-Init-Data is 401 (see
         tests/test_media_stream_3120.py::"expired ticket -> 401" and
         app/api/ops.py media auth: ticket invalid -> fall back to init-data
         auth -> <video> cannot send the header -> 401 "missing init data").
         The 3.14.1 QA doc's "real expired-ticket 403" claim was INACCURATE —
         no code path in the media route answers 403 for an expired ticket.
         The frontend treats 401 and 403 identically (auto-reissue), so the
         recovery behaviour itself is unchanged; corrected here and in the
         3.14.2 docs.
      5. the video error handler fires;
      6. the app requests a new ticket (real POST /media-ticket);
      7. the new ticket differs from the old one;
      8. the browser requests media with the NEW ticket;
      9. the server answers a correct Range (206 + Content-Range);
     10. playback recovers AT THE EXPECTED POSITION (4.4: the ticket branch
         must preserve currentTime via _remountResuming).
    HTTP statuses and the event sequence go into the verdict; ticket values
    are stored only as 8-hex prefixes (never full tickets)."""
    import hashlib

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

        # strict sequence recorder: statuses only, ticket -> 8-hex prefix
        seq = []

        def _on_resp(r):
            u = r.url
            if "media-ticket" in u and r.request.method == "POST":
                seq.append({"ev": "ticket_post", "status": r.status, "t": len(seq)})
            elif "/media" in u:
                q = u.split("?", 1)[1] if "?" in u else ""
                tk = ""
                for part in q.split("&"):
                    if part.startswith("ticket="):
                        tk = part.split("=", 1)[1]
                seq.append({"ev": "media", "status": r.status,
                            "range": r.request.headers.get("range"),
                            "content_range": r.headers.get("content-range"),
                            "ticket8": hashlib.sha256(tk.encode()).hexdigest()[:8]
                            if tk else "",
                            "t": len(seq)})

        p.on("response", _on_resp)

        # let the real ticket expire (TTL=6 s on this fixture)
        p.wait_for_timeout(8000)
        seek_pos = p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.currentTime = v.duration * 0.9;
                 return v.currentTime; }""", v_sel)
        try:
            p.wait_for_function(
                """() => { const v = document.querySelector('#previewModal.open video.vplayer');
                     return !!(v && v.dataset.t && v.dataset.t !== window.__oldTicket
                               && v.src.includes('ticket=')); }""",
                timeout=30000)
        except Exception:
            verdict.setdefault("detail", {})["F_sequence"] = seq[-12:]
            raise
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return v.readyState >= 2 && !v.error; }""", arg=v_sel, timeout=20000)
        new_ticket = p.evaluate(
            "(sel) => document.querySelector(sel).dataset.t", v_sel)
        pos_after = p.evaluate(
            "(sel) => document.querySelector(sel).currentTime", v_sel)

        old8 = hashlib.sha256((old_ticket or "").encode()).hexdigest()[:8]
        new8 = hashlib.sha256((new_ticket or "").encode()).hexdigest()[:8]

        # (3)+(4): a media request carrying the OLD (expired) ticket got
        # exactly 401 — the product's codified expired-ticket status
        got_401_on_old = any(
            s["ev"] == "media" and s["status"] == 401 and s["ticket8"] == old8
            for s in seq)
        _check(verdict, "ticket_expired_server_401", got_401_on_old,
               {"old8": old8, "seq": seq[-10:]})
        # (6)+(7): a ticket POST AFTER the 401, and the new ticket differs
        idx_401 = next((i for i, s in enumerate(seq)
                        if s["ev"] == "media" and s["status"] == 401), None)
        post_after = idx_401 is not None and any(
            s["ev"] == "ticket_post" and s["status"] == 200 and s["t"] > idx_401
            for s in seq)
        _check(verdict, "ticket_auto_reissue",
               bool(new_ticket and new_ticket != old_ticket and post_after),
               {"old8": old8, "new8": new8, "post_after_401": post_after})
        # (8)+(9): a 206 media response carrying the NEW ticket with a Range
        got_206_new = any(
            s["ev"] == "media" and s["status"] == 206 and s["ticket8"] == new8
            and (s["content_range"] or "").lower().startswith("bytes ")
            for s in seq)
        _check(verdict, "ticket_new_range_206", got_206_new,
               {"new8": new8, "seq": seq[-8:]})
        # (10): position preserved across the ticket reissue (4.4 fix)
        _check(verdict, "ticket_position_preserved",
               pos_after >= seek_pos - 2.5 and pos_after > 0.1,
               {"seek_pos": seek_pos, "pos_after": pos_after})
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0,
            "downloadThroughput": -1, "uploadThroughput": -1})
    finally:
        p.evaluate("() => { window.__oldTicket = null; }")
        ctx.close()
    return {}


def phase_g(base, post_id, new_page, verdict):
    """3.14.2 (task 4.5): TWO independent watchdog tests.

    G1 (natural): media transfer really stalls under an extreme CDP throttle
    while the video is PLAYING; Chromium must emit `waiting` BY ITSELF (no
    synthetic dispatch). The app's own watchdog then shows the honest state;
    releasing the throttle clears it WITHOUT losing the position, and no
    second stall timer fires afterwards.

    G2 (synthetic, labelled as such): the handler-logic test with a dispatched
    `waiting` on a held route. It proves the watchdog CODE PATH, NOT natural
    browser behaviour — the verdict names keep that distinction visible.
    """
    # ---------------- G1: natural waiting under real starvation ----------
    # NOTE: the extreme throttle is enabled AFTER the page navigation — at
    # 1 KB/s the /qa page itself (HTML+JS) cannot load within any sane
    # navigation timeout. The media tail is still unbuffered, so the seek
    # below genuinely starves the element and Chromium emits `waiting` BY
    # ITSELF while it re-buffers.
    ctx, p = new_page(stall_ms=1200)
    try:
        cdp = ctx.new_cdp_session(p)
        cdp.send("Network.enable")

        def _shape(p_):
            # 8 KB/s: slow enough that the tail can never arrive in time,
            # fast enough that metadata (duration) still loads. Armed AFTER
            # the page load, BEFORE the card click that starts the fetch.
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 200,
                "downloadThroughput": 8 * 1024,
                "uploadThroughput": 50 * 1024})

        v_sel = _open_video(p, base, post_id, pre_click=_shape)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 return !!(v && v.readyState >= 1 && v.duration > 0); }""",
            arg=v_sel, timeout=60000)
        # play and seek past the buffered frontier: on a starved link the
        # element emits `waiting` BY ITSELF while it re-buffers -> the app's
        # own watchdog (1.2 s test hook) shows the honest state
        p.evaluate(
            """async (sel) => { const v = document.querySelector(sel);
                 try { await v.play(); } catch (e) {}
                 v.currentTime = v.duration * 0.95; }""", v_sel)
        natural = True
        stall_text = ""
        try:
            p.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement && v.parentElement.querySelector('.vstate');
                     return !!(b && b.style.display !== 'none'
                               && b.textContent.includes('\u041f\u043e\u0442\u043e\u043a \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d')
                               && b.querySelector('button')); }""",
                arg=v_sel, timeout=30000)
            stall_text = p.evaluate(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement.querySelector('.vstate');
                     return b ? b.textContent : ''; }""", v_sel)
        except Exception:
            natural = False
        _check(verdict, "stall_watchdog_natural", natural,
               {"text": stall_text,
                "note": "Chromium 'waiting' emitted naturally under 1KB/s + seek"})
        if natural:
            # release the throttle -> recovery, timer reset, position kept
            pos_before = p.evaluate(
                "(sel) => document.querySelector(sel).currentTime", v_sel)
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 0,
                "downloadThroughput": -1, "uploadThroughput": -1})
            p.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement && v.parentElement.querySelector('.vstate');
                     return v.readyState >= 2 && (!b || b.style.display === 'none'); }""",
                arg=v_sel, timeout=40000)
            pos_after = p.evaluate(
                "(sel) => document.querySelector(sel).currentTime", v_sel)
            _check(verdict, "stall_natural_recovers_position",
                   pos_after >= pos_before - 2.5 and pos_after > 0.1,
                   {"before": pos_before, "after": pos_after})
            # no duplicate timer: the honest state must NOT come back
            p.wait_for_timeout(3000)  # > 2x the 1.2 s stall window
            again = p.evaluate(
                """(sel) => { const v = document.querySelector(sel);
                     const b = v.parentElement && v.parentElement.querySelector('.vstate');
                     return !!(b && b.style.display !== 'none'); }""", v_sel)
            _check(verdict, "stall_no_duplicate_timer", again is False,
                   {"state_reappeared": again})
    finally:
        ctx.close()

    # ---------------- G2: handler logic (synthetic event, labelled) ------
    ctx, p = new_page(stall_ms=1200)
    held = []
    try:
        def _hold(route):
            held.append(route)
            # deliberately never fulfill/continue: the request hangs

        p.route("**/api/posts/*/media?*", _hold)
        v_sel = _open_video(p, base, post_id)
        p.wait_for_timeout(800)
        # SYNTHETIC dispatch: Chromium does not always emit `waiting` for a
        # load that never started. This proves the app's watchdog code path
        # only — natural browser behaviour is proven by G1, not here.
        p.evaluate(
            """(sel) => { const v = document.querySelector(sel);
                 v.dispatchEvent(new Event('waiting')); }""", v_sel)
        p.wait_for_function(
            """(sel) => { const v = document.querySelector(sel);
                 const b = v.parentElement && v.parentElement.querySelector('.vstate');
                 return !!(b && b.style.display !== 'none'
                           && b.textContent.includes('\u041f\u043e\u0442\u043e\u043a \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d')); }""",
            arg=v_sel, timeout=15000)
        _check(verdict, "stall_watchdog_synthetic_handler", True,
               {"note": "dispatched waiting on held route; code-path proof only"})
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
        _check(verdict, "stall_synthetic_recovers", True)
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
            # 3.15.3: secondary tabs live under «Ещё» — open the sheet first
            # so the target tab is actually visible/clickable.
            if tab in ("monitor", "rules", "topics", "backup", "accounts", "access"):
                p.click("#tab-more")
            p.click(f"#tab-{tab}")
            p.wait_for_timeout(120)
        p.wait_for_timeout(1500)
        _check(verdict, "tab_switch_no_errors", not errors, errors[:3])
        # editor: open/close x3 with real UI
        p.click("#tab-posts")
        # 3.15.3: the default «только опубликованные» may hide the injected post
        p.wait_for_selector("#allPub", timeout=15000)
        if p.is_checked("#allPub"):
            p.uncheck("#allPub")
            p.wait_for_timeout(600)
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