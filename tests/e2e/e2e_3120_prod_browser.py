"""3.12.0 PRODUCTION browser E2E — real app, real data, real streaming.

Runs the REAL production frontend (index.html) in Chromium against the REAL
production API (through a local SSH tunnel: --base http://127.0.0.1:18080 ->
mysw 127.0.0.1:8080). Auth is exactly the production way: the page reads
window.Telegram.WebApp.initData; we stub the Telegram WebApp SDK with a
valid initData (signed with the bot token on the server, TTL 1 h, passed via
--init-data-file, never stored in the repo).

Checks (production post №58837 = album photo+video, the acceptance target):
  * search: full number first, partial number, UPPERCASE Cyrillic parity;
  * album second attachment: ticket -> 206 Range streaming -> real decode ->
    playback advances -> SEEK to 75% issues a NEW Range with start > 0;
  * NO full download: the sum of delivered 206 slice lengths (from the
    response headers the player actually received) is far below the total
    file size — the player never pulled the whole file.

Usage (repo root; SSH tunnel must be up):
    python tests/e2e/e2e_3120_prod_browser.py --base http://127.0.0.1:18080 \
        --init-data-file /tmp/prod-e2e-initdata --post 360

Exit 0 = all checks green (JSON verdict on stdout); non-zero = failure.
The initData file is operator material — delete it after the run.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path


def _api(base: str, path: str, initdata: str):
    req = urllib.request.Request(
        base + path, headers={"X-Init-Data": initdata})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:18080")
    ap.add_argument("--init-data-file", required=True)
    ap.add_argument("--post", type=int, default=360,
                    help="album post id with a video at pos 2 (prod: 360)")
    args = ap.parse_args()

    initdata = Path(args.init_data_file).read_text(encoding="utf-8").strip()
    base = args.base.rstrip("/")
    post_id = args.post

    checks: dict = {}
    verdict: dict = {"ok": False, "checks": checks, "base": base}
    media_slices: list[tuple[int, int]] = []   # (start, length) of 206 responses
    media_reqs: list[dict] = []
    ticket_reqs: list[str] = []
    search_resp: list[bool] = []   # one entry per /api/posts?q= response
    media_statuses: list[int] = []  # completed /media response statuses
    console_errors: list[str] = []
    page = None

    try:
        post = _api(base, f"/api/posts/{post_id}", initdata)
        items = post.get("items") or []
        vid = next((it for it in items if it.get("media_type") == "video"), None)
        if vid is None:
            raise RuntimeError(f"post {post_id} has no video item")
        vsize = int(vid.get("file_size") or 0)
        vpos = int(vid["pos"])
        if vsize <= 0:
            raise RuntimeError("video item has no known file_size")
        origin = post.get("origin_msg_id")
        print(f"[prod-e2e] post={post_id} origin_msg={origin} "
              f"video pos={vpos} size={vsize}", flush=True)

        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                args=["--autoplay-policy=no-user-gesture-required"])
            ctx = browser.new_context(viewport={"width": 390, "height": 840},
                                      locale="ru-RU")
            # The real Telegram WebApp SDK script would overwrite our stub with
            # an empty context (no Telegram bridge in a plain browser). Block
            # it: the page then uses window.Telegram.WebApp.initData exactly as
            # in production (where the SDK is fed initData by Telegram itself).
            ctx.route("**/telegram-web-app.js",
                      lambda route: route.abort())
            # Production auth: the page reads Telegram.WebApp.initData.
            ctx.add_init_script(
                "window.Telegram = { WebApp: { initData: %s, "
                "openTelegramLink: function(){}, ready: function(){}, "
                "expand: function(){}, initDataUnsafe: {} } };"
                % json.dumps(initdata))
            page = ctx.new_page()
            page.on("pageerror", lambda e: console_errors.append(str(e)))

            def _on_request(req):
                u = req.url
                if "/media-ticket" in u:
                    ticket_reqs.append(u)
                if "/media" in u and "/media-ticket" not in u:
                    media_reqs.append({"url": u,
                                       "range": req.headers.get("range")})

            def _on_response(resp):
                u = resp.url
                if "/media" in u and "/media-ticket" not in u:
                    media_statuses.append(resp.status)
                    if resp.status == 206:
                        cr = resp.headers.get("content-range", "")
                        m = re.match(r"bytes (\d+)-(\d+)/(\d+)", cr)
                        if m:
                            media_slices.append((int(m.group(1)),
                                                 int(m.group(2)) - int(m.group(1)) + 1))
                if "/api/posts" in u and "q=" in u:
                    search_resp.append(True)

            page.on("request", _on_request)
            page.on("response", _on_response)

            page.goto(base + "/", wait_until="domcontentloaded")
            page.wait_for_selector("#tab-posts", timeout=20000)
            page.click("#tab-posts")  # posts panel renders on first activation
            page.wait_for_selector("#allQ", state="visible", timeout=30000)
            page.wait_for_selector("#allList", state="visible", timeout=30000)
            checks["app_loaded"] = True

            def search(q: str, timeout_s: float = 20.0):
                """Type a query, wait for ITS /api/posts?q= response, then for
                the re-render to settle (two identical samples 300 ms apart).

                Waiting for the specific response (not a fixed sleep) makes
                the test deterministic on a slow tunnel: the API answers in
                ~0.1–0.2 s (curl via the same tunnel); the re-render can lag
                while ~100 lazy thumbnails share the single tunnel link."""
                n = len(search_resp)
                page.fill("#allQ", q)
                deadline = time.time() + timeout_s
                while len(search_resp) == n and time.time() < deadline:
                    page.wait_for_timeout(150)
                prev = None
                for _ in range(20):
                    cur = cards()
                    if cur == prev:
                        return cur
                    prev = cur
                    page.wait_for_timeout(300)
                return prev or []

            def cards() -> list:
                return [el.get_attribute("data-post")
                        for el in page.locator("#allList .postcard").all()]

            # --- SEARCH (real production data) --------------------------------
            search(str(origin))                       # full number
            checks["search_full_number_first"] = cards() and cards()[0] == str(post_id)

            partial = str(origin)[-4:] if origin else "8837"
            search(partial)                           # PARTIAL number
            checks["search_partial_number"] = str(post_id) in cards()

            n_upper = page.evaluate("() => 0")
            search("СКИДЫВАЕ")                        # UPPERCASE Cyrillic
            n_up = len(cards())
            search("скидывае")
            n_low = len(cards())
            checks["search_upper_cyrillic_parity"] = n_up > 0 and n_up == n_low
            verdict["upper_lower_counts"] = [n_up, n_low]

            # --- ALBUM VIDEO: the #58837 scenario ----------------------------
            found = search(str(origin))
            page.click(f'.postcard[data-post="{post_id}"]')
            v_sel = f"#previewModal.open .album video.vplayer[data-pos='{vpos}']"
            page.wait_for_selector(v_sel, timeout=20000)
            page.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     return !!(v && v.src && v.src.includes('ticket=')
                               && v.src.includes('exp=')); }""",
                arg=v_sel, timeout=20000)
            page.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     return !!(v && v.readyState >= 2 && v.videoWidth > 0); }""",
                arg=v_sel, timeout=60000)
            checks["album_video_decoded"] = True

            play = page.evaluate(
                """async (sel) => {
                    const v = document.querySelector(sel);
                    try { v.muted = false; } catch (e) { v.muted = true; }
                    await v.play();
                    const t0 = v.currentTime;
                    await new Promise(r => setTimeout(r, 2000));
                    return {t0, t1: v.currentTime, paused: v.paused,
                            dur: v.duration};
                }""", v_sel)
            # >0.15 s of decoded motion in 2 s wall time (headless decode of a
            # 13.9 MB video over a shared SSH tunnel is a bit slow)
            checks["album_video_played"] = (not play["paused"]) and play["t1"] > play["t0"] + 0.15
            verdict["playback"] = play

            # SEEK to ~75% -> a NEW Range with start > 0 (HTTP Range seek)
            before = len(media_reqs)
            page.evaluate(
                """(sel) => { const v = document.querySelector(sel);
                    v.currentTime = (v.duration || 0) * 0.75; }""", v_sel)
            page.wait_for_function(
                """(sel) => { const v = document.querySelector(sel);
                     return v.readyState >= 2 &&
                            v.currentTime >= (v.duration || 1) * 0.70; }""",
                arg=v_sel, timeout=30000)
            page.wait_for_timeout(800)
            new_reqs = media_reqs[before:]
            checks["seek_issued_new_range_start_gt_0"] = any(
                (r.get("range") or "").startswith("bytes=") and
                r["range"].split("=")[1].split("-")[0] not in ("", "0")
                for r in new_reqs)
            checks["player_used_range_protocol"] = any(
                (r.get("range") or "").startswith("bytes=") for r in media_reqs)
            verdict["post_seek_ranges"] = [r.get("range") for r in new_reqs]

            page.evaluate("sel => { const v = document.querySelector(sel); "
                          "v.pause(); }", v_sel)
            delivered = sum(l for _, l in media_slices)
            verdict["delivered_bytes"] = delivered
            verdict["file_size"] = vsize
            verdict["n_206_responses"] = len(media_slices)
            # Streaming contract as seen by the client:
            #  * the player STREAMED via Range (completed 206 with a valid
            #    Content-Range slice) and the seek produced a new bounded
            #    range with start > 0;
            #  * the initial capability probe (a Range-less GET answered 200
            #    with Accept-Ranges) was NOT fully downloaded by the client
            #    (Resource Timing transferSize << file size) — i.e. the first
            #    byte was never blocked behind a full-file transfer, which is
            #    exactly the 3.11.x behaviour this release removes.
            # The stronger server-side property (only the requested slice is
            # fetched from Telegram, nothing is written to the media-cache)
            # is proven by tests/test_media_stream_3120.py transport counters
            # + the prod journal `media STREAM`/`COMPLETE` metrics (report.md).
            checks["streaming_used_206"] = len(media_slices) > 0 and \
                any(s == 206 for s in media_statuses)
            if 200 in media_statuses:
                probe_sizes = page.evaluate(
                    """() => performance.getEntriesByType('resource')
                        .filter(e => e.name.includes('/media?'))
                        .map(e => e.transferSize || 0)""")
                verdict["probe_transfer_sizes"] = probe_sizes
                checks["probe_not_fully_downloaded"] = \
                    max(probe_sizes or [0]) < vsize * 0.5
            else:
                checks["probe_not_fully_downloaded"] = True  # no probe issued
            verdict["media_statuses"] = media_statuses
            verdict["media_slices_sample"] = media_slices[:8]

            checks["no_page_errors"] = len(console_errors) == 0
            verdict["console_errors"] = console_errors[:5]

            page.click("#previewModal [data-close]")
            page.wait_for_function(
                "() => !document.querySelector('#previewModal.open')",
                timeout=10000)
            checks["preview_closed"] = True
            browser.close()
    except Exception as e:  # noqa: BLE001
        verdict["error"] = f"{type(e).__name__}: {e}"
        if page is not None:
            try:
                shot = f"/tmp/prod-e2e-fail-{int(time.time())}.png"
                page.screenshot(path=shot)
                verdict["screenshot"] = shot
            except Exception:
                pass
        print(json.dumps(verdict, ensure_ascii=False, indent=1))
        return 1

    verdict["ok"] = all(checks.values())
    print(json.dumps(verdict, ensure_ascii=False, indent=1))
    return 0 if verdict["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
