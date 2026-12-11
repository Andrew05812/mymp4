"""Real browser playback E2E for the 2026-12-11 media fix (list -> open -> play).

Drives the REAL fixture app and the REAL frontend in Playwright Chromium.
A video post is injected whose bytes are a genuine, browser-decodable WebM
(`--video-file`), then the script clicks through the Mini App UI exactly like
a user: «Посты» tab -> search № -> post card -> preview sheet. Assertions:

  * the native <video> player requests a media-ticket (full auth gate) and
    streams via the ticket URL (src contains exp=...&ticket=...),
  * the server answers the media request with video/webm (magic-byte sniffed),
  * the browser really DECODES the video (videoWidth > 0, readyState >= 2),
  * playback actually ADVANCES (currentTime grows while playing),
  * Chromium decoded AUDIO bytes (webkitAudioDecodedByteCount > 0) -- the
    "со звуком" part, verified in-browser where the API exposes it,
  * no honest-error overlay («Не удалось загрузить видео») remains.

The bytes travel the production pipeline end to end: PostCapture ->
media_cache (atomic download) -> ticket issuance -> Range streaming -> <video>.
This is NOT an API-only check and NOT a simulated playback.

Usage (from the repository root, in an environment that has playwright):
    python -m pip install playwright && playwright install chromium
    ffmpeg -y -f lavfi -i "testsrc2=size=320x240:rate=25:duration=3" \
        -f lavfi -i "sine=frequency=440:duration=3" -c:v libvpx -b:v 200k \
        -c:a libopus -shortest /tmp/e2e-playback.webm
    python tests/e2e/e2e_media_playback_20261211.py --port 8097 \
        --video-file /tmp/e2e-playback.webm --shot /tmp/e2e-playback.png

Exit code 0 = playback verified (JSON verdict on stdout); non-zero = failure
(diagnostic JSON on stderr). The fixture server is started and stopped here;
nothing outside the throwaway --workdir and the fixture port is touched.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "e2e"))

from fixture_app import init_data  # noqa: E402  (fixture helper, repo-local)
from playwright.sync_api import sync_playwright  # noqa: E402

MSG_ID = 424211
SOURCE_ID = 1001


def _api(path: str, data: dict | None = None, initdata: str | None = None):
    headers = {"Content-Type": "application/json"}
    if initdata:
        headers["X-Init-Data"] = initdata
    req = urllib.request.Request(
        path, data=json.dumps(data).encode() if data is not None else None,
        headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def _wait_port(port: int, proc: subprocess.Popen, log: Path, timeout: float = 40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"fixture exited early rc={proc.returncode}; log:\n"
                + (log.read_text(errors="replace")[-2000:] if log.exists() else ""))
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError("fixture did not open its port in time")


def main() -> int:
    ap = argparse.ArgumentParser(description="real browser playback E2E")
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--video-file", required=True,
                    help="real browser-decodable video (WebM) for the fixture")
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--shot", default=None, help="screenshot path (evidence)")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()

    video = Path(args.video_file)
    if not video.is_file():
        print(json.dumps({"ok": False, "error": f"no video file: {video}"}))
        return 2

    workdir = Path(args.workdir or f"/tmp/qa-playback-{args.port}")
    # Start from a clean slate: cache keys are content-addressed and stable
    # across runs, so a stale media-cache would be served verbatim instead of
    # exercising the download path (and could hold bytes from an older run).
    if workdir.exists():
        shutil.rmtree(workdir)
    log_path = Path(f"/tmp/e2e-playback-fixture-{args.port}.log")
    base = f"http://127.0.0.1:{args.port}"
    initdata = init_data()

    fixture = subprocess.Popen(
        [sys.executable, str(ROOT / "tests" / "e2e" / "fixture_app.py"),
         "--port", str(args.port), "--workdir", str(workdir),
         "--video-file", str(video)],
        cwd=str(ROOT), stdout=log_path.open("wb"), stderr=subprocess.STDOUT)
    print(f"[e2e] fixture argv: {' '.join(map(str, fixture.args))}", flush=True)

    verdict: dict = {"ok": False, "post_id": None, "checks": {}}
    page = None
    try:
        _wait_port(args.port, fixture, log_path)

        # -- inject the video post through the REAL capture pipeline ----------
        _api(f"{base}/api/_qa/inject-message",
             {"source_id": SOURCE_ID, "msg_id": MSG_ID, "kind": "video",
              "caption": "E2E-видео 2026-12-11", "file_id": f"qafile-playback-{MSG_ID}"})
        posts = _api(f"{base}/api/posts?limit=100", initdata=initdata)
        rows = posts.get("posts") or []
        post = next((p for p in rows if p.get("origin_msg_id") == MSG_ID), None)
        if post is None:
            post = next((p for p in rows
                         if f"playback-{MSG_ID}" in json.dumps(p)), None)
        if post is None:
            raise RuntimeError(f"injected post not found in /api/posts "
                               f"({len(rows)} rows)")
        post_id = post["id"]
        verdict["post_id"] = post_id
        print(f"[e2e] injected video post id={post_id} msg={MSG_ID}", flush=True)

        # -- browser: list -> open -> play ------------------------------------
        media_responses: list[dict] = []
        console_errors: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                # allow unmuted playback so the audio track really decodes
                args=["--autoplay-policy=no-user-gesture-required"])
            try:
                ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                          locale="ru-RU")
                page = ctx.new_page()
                page.on("pageerror", lambda e: console_errors.append(str(e)))
                page.on("console",
                        lambda m: console_errors.append(m.text)
                        if m.type == "error" else None)

                def _on_response(r):
                    if "/api/posts/" in r.url and ("/media" in r.url):
                        media_responses.append({
                            "kind": r.url.split("/api/posts/")[1].split("/")[0],
                            "path": r.url.split("?")[0].split("/api")[1],
                            "status": r.status,
                            "content_type": r.headers.get("content-type"),
                            "has_ticket_query": "ticket=" in r.url})
                page.on("response", _on_response)

                page.goto(f"{base}/qa", wait_until="domcontentloaded")
                page.wait_for_function("() => !!window.tgvPosts", timeout=15000)

                # LIST: the real «Посты» tab
                page.click("#tab-posts")
                page.wait_for_selector("#allList .postcard, #allList",
                                       timeout=15000)
                card_sel = f'.postcard[data-post="{post_id}"]'
                try:
                    page.wait_for_selector(card_sel, timeout=6000)
                except Exception:
                    # the injected post may sit beyond the first page: search №
                    page.fill("#allQ", str(MSG_ID))
                    page.wait_for_selector(card_sel, timeout=15000)
                verdict["checks"]["list_card_visible"] = True

                # OPEN: click the card like a user -> preview sheet
                page.click(card_sel)
                v_sel = f"#previewModal.open video.vplayer[data-post='{post_id}']"
                page.wait_for_selector(v_sel, timeout=15000)

                # the player must use the ticket flow (no initData header possible)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.src && v.src.includes('ticket=')
                                   && v.src.includes('exp=')); }""",
                    arg=v_sel, timeout=15000)
                verdict["checks"]["ticket_src"] = True

                # DECODE: real dimensions from the real bytes
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.readyState >= 2 && v.videoWidth > 0); }""",
                    arg=v_sel, timeout=30000)
                dims = page.evaluate(
                    """(sel) => { const v = document.querySelector(sel);
                         return {w: v.videoWidth, h: v.videoHeight,
                                 dur: v.duration, ready: v.readyState}; }""",
                    v_sel)

                # PLAY: real advancement; audio decoded where Chromium reports it
                play = page.evaluate(
                    """async (sel) => {
                        const v = document.querySelector(sel);
                        let unmuted = true;
                        try { v.muted = false; await v.play(); }
                        catch (e) { unmuted = false; v.muted = true; await v.play(); }
                        const t0 = v.currentTime;
                        await new Promise(r => setTimeout(r, 1500));
                        return {t0, t1: v.currentTime, paused: v.paused,
                                unmuted, audio_bytes:
                                  (v.webkitAudioDecodedByteCount ?? null)};
                    }""", v_sel)

                # honest states: the overlay must not show an error now
                vstate = page.evaluate(
                    """(sel) => { const v = document.querySelector(sel);
                         const b = v.parentElement && v.parentElement.querySelector('.vstate');
                         return b ? (b.style.display === 'none' ? '' : b.textContent) : ''; }""",
                    v_sel)

                if args.shot:
                    page.screenshot(path=args.shot)
                    verdict["screenshot"] = args.shot
                browser.close()
            except Exception:
                try:
                    browser.close()
                except Exception:
                    pass
                raise

        media_stream = [m for m in media_responses if m["path"].endswith("/media")
                        or "/media?" in m["path"]]
        ticket_calls = [m for m in media_responses if "media-ticket" in m["path"]]
        checks = verdict["checks"]
        checks["media_ticket_issued"] = any(
            m["status"] == 200 for m in ticket_calls)
        checks["media_streamed"] = any(
            m["status"] in (200, 206) and (m["content_type"] or "").startswith("video/")
            for m in media_stream)
        checks["media_via_ticket_url"] = any(
            m["status"] in (200, 206) and m["has_ticket_query"] for m in media_stream)
        checks["decoded"] = dims["w"] > 0 and dims["ready"] >= 2
        checks["playback_advanced"] = (not play["paused"]) and play["t1"] > play["t0"] + 0.3
        checks["audio_decoded"] = (play["audio_bytes"] or 0) > 0
        checks["no_error_overlay"] = ("Не удалось" not in vstate)
        verdict["video"] = {"dimensions": f'{dims["w"]}x{dims["h"]}',
                            "duration_s": round(dims["dur"], 2),
                            "readyState": dims["ready"]}
        verdict["playback"] = {**play, "t1_minus_t0": round(play["t1"] - play["t0"], 2)}
        verdict["media_responses"] = media_responses
        verdict["vstate_text"] = vstate
        verdict["console_errors"] = console_errors[-5:]
        verdict["ok"] = all(checks.values())
        print(json.dumps(verdict, ensure_ascii=False, indent=1))
        return 0 if verdict["ok"] else 1
    except Exception as e:  # honest failure with diagnostics
        verdict["error"] = f"{type(e).__name__}: {e}"
        try:
            verdict["console_errors"] = console_errors[-5:]  # noqa: F821
        except NameError:
            pass
        try:
            verdict["media_responses"] = media_responses[-10:]  # noqa: F821
        except NameError:
            pass
        if page is not None:
            try:
                verdict["page_url"] = page.url
            except Exception:
                pass
            try:
                verdict["vstate_text"] = page.evaluate(
                    """() => { const b = document.querySelector('#previewModal .vstate');
                         return b ? b.textContent : null; }""")
            except Exception:
                pass
            try:
                verdict["video_state"] = page.evaluate(
                    """() => { const v = document.querySelector('video.vplayer');
                         if (!v) return null;
                         return {src: (v.src || '').split('?')[0],
                                 ready: v.readyState, network: v.networkState,
                                 err: v.error ? v.error.code : null,
                                 w: v.videoWidth}; }""")
            except Exception:
                pass
        print(json.dumps(verdict, ensure_ascii=False, indent=1), file=sys.stderr)
        return 1
    finally:
        fixture.terminate()
        try:
            fixture.wait(timeout=10)
        except Exception:
            fixture.kill()


if __name__ == "__main__":
    sys.exit(main())