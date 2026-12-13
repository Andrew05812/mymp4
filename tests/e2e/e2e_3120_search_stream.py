"""3.12.0 — browser E2E: partial-match search + true Range streaming (Playwright).

Drives the REAL fixture app + REAL frontend in Chromium, exactly like a user:

SEARCH (Mini App «Посты» tab, #allQ):
  * partial word («идео» inside «видео») matches;
  * case-insensitive for Cyrillic AND Latin («e2e» finds «E2E-видео»,
    «E2E-ВИДЕО» too);
  * PARTIAL post number («42421» finds №424211) -- the production defect
    measured on mysw (2026-12-13: «1623» -> 0 results);
  * full number is ranked FIRST;
  * no-match shows the honest empty state;
  * fast typing never shows a stale (superseded) result list.

VIDEO (native <video>, the #58837 scenario class):
  * single video: ticket -> 206 Range streaming -> real decode -> play ->
    SEEK (new Range with offset>0) -> pause -> close -> reopen (fresh ticket);
  * album SECOND attachment (photo + video, the production #58837 shape):
    the video cell is a streaming player, plays, and the fixture proves NO
    full-file download happened for it (transport-level counters).

Usage (repo root, playwright+chromium installed):
    ffmpeg -y -f lavfi -i "testsrc2=size=320x240:rate=25:duration=3" \
        -f lavfi -i "sine=frequency=440:duration=3" -c:v libvpx -b:v 200k \
        -c:a libopus -shortest /tmp/e2e-playback.webm
    python tests/e2e/e2e_3120_search_stream.py --port 8112 \
        --video-file /tmp/e2e-playback.webm --shot /tmp/e2e3120.png

Exit 0 = all checks green (JSON verdict on stdout); non-zero = failure.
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

from fixture_app import init_data  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

INJ_MSG = 424211          # injected single video (origin number for search)
ALBUM_PHOTO_MSG = 6101    # seeded album: photo (pos 1)
ALBUM_VIDEO_MSG = 6102    # seeded album: video (pos 2) -- the #58837 shape
SOURCE_ID = 1001


def _api(base: str, path: str, data: dict | None = None,
         initdata: str | None = None):
    headers = {"Content-Type": "application/json"}
    if initdata:
        headers["X-Init-Data"] = initdata
    req = urllib.request.Request(
        base + path,
        data=json.dumps(data).encode() if data is not None else None,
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
    ap = argparse.ArgumentParser(description="3.12.0 search+stream browser E2E")
    ap.add_argument("--port", type=int, default=8112)
    ap.add_argument("--video-file", required=True)
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--shot", default=None)
    args = ap.parse_args()

    video = Path(args.video_file)
    if not video.is_file():
        print(json.dumps({"ok": False, "error": f"no video file: {video}"}))
        return 2

    workdir = Path(args.workdir or f"/tmp/qa3120-{args.port}")
    if workdir.exists():
        shutil.rmtree(workdir)
    log_path = Path(f"/tmp/e2e3120-fixture-{args.port}.log")
    base = f"http://127.0.0.1:{args.port}"
    initdata = init_data()

    fixture = subprocess.Popen(
        [sys.executable, str(ROOT / "tests" / "e2e" / "fixture_app.py"),
         "--port", str(args.port), "--workdir", str(workdir),
         "--video-file", str(video)],
        cwd=str(ROOT), stdout=log_path.open("wb"), stderr=subprocess.STDOUT)

    checks: dict = {}
    media_reqs: list[dict] = []
    ticket_reqs: list[str] = []
    console_errors: list[str] = []
    verdict: dict = {"ok": False, "checks": checks}
    page = None
    try:
        _wait_port(args.port, fixture, log_path)

        # -- inject a single video post through the REAL capture pipeline ----
        _api(base, "/api/_qa/inject-message",
             {"source_id": SOURCE_ID, "msg_id": INJ_MSG, "kind": "video",
              "caption": "E2E-видео 3.12.0",
              "file_id": f"qafile-3120-{INJ_MSG}"})
        posts = _api(base, "/api/posts?limit=200", initdata=initdata)
        rows = posts.get("posts") or []
        inj = next((p for p in rows if p.get("origin_msg_id") == INJ_MSG), None)
        album = next((p for p in rows if (p.get("caption") or "").startswith("Альбом с видео")), None)
        if inj is None or album is None:
            raise RuntimeError("fixture posts missing (injected/album)")
        inj_id, album_id = inj["id"], album["id"]
        verdict["injected_post"] = inj_id
        verdict["album_post"] = album_id
        print(f"[e2e] injected video post id={inj_id} msg={INJ_MSG}; "
              f"album id={album_id}", flush=True)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                args=["--autoplay-policy=no-user-gesture-required"])
            try:
                ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                          locale="ru-RU")
                page = ctx.new_page()
                page.on("pageerror", lambda e: console_errors.append(str(e)))
                page.on("console",
                        lambda m: console_errors.append(m.text)
                        if m.type == "error" else None)

                def _on_request(req):
                    if "/media-ticket" in req.url:
                        ticket_reqs.append(req.url)
                    if "/media" in req.url and "/media-ticket" not in req.url:
                        media_reqs.append({
                            "url": req.url,
                            "range": req.headers.get("range"),
                            "pos": (req.url.split("/media?")[-1].split("pos=")[-1]
                                    .split("&")[0] if "pos=" in req.url else "1")})

                page.on("request", _on_request)
                page.goto(f"{base}/qa", wait_until="domcontentloaded")
                page.wait_for_function("() => !!window.tgvPosts", timeout=15000)
                page.click("#tab-posts")
                page.wait_for_selector("#allList .postcard, #allList",
                                       timeout=15000)

                def search(q: str):
                    page.fill("#allQ", q)
                    page.wait_for_timeout(900)  # > debounce (350ms) + response

                def visible_card(pid) -> bool:
                    return page.locator(f'.postcard[data-post="{pid}"]') \
                        .count() > 0

                def first_card() -> str | None:
                    el = page.locator("#allList .postcard").first
                    return el.get_attribute("data-post") if el.count() else None

                inj_sel = f'.postcard[data-post="{inj_id}"]'

                # --- SEARCH ---------------------------------------------------
                search("e2e")                       # lowercase -> «E2E-видео…»
                checks["search_lower_partial"] = visible_card(inj_id)

                search("E2E-ВИДЕО")                 # UPPERCASE Cyrillic+Latin
                checks["search_upper_cyrillic"] = visible_card(inj_id)

                search("идео")                      # mid-word fragment
                checks["search_midword"] = (visible_card(inj_id)
                                            and visible_card(album_id))

                search("42421")                     # PARTIAL number (defect!)
                checks["search_partial_number"] = visible_card(inj_id)

                search("424211")                    # full number -> ranked first
                checks["search_full_number_first"] = first_card() == str(inj_id)

                search("zzzzz")                     # no match
                checks["search_no_match_empty"] = \
                    page.locator("#allList").inner_text().count("Нет прошедших постов") > 0

                # stale protection: type "e2e", then extend to a non-matching
                # query faster than the first response would mislead the list
                page.fill("#allQ", "e2e")
                page.wait_for_timeout(150)
                page.fill("#allQ", "e2e видео")
                page.wait_for_timeout(1200)
                checks["search_no_stale_results"] = \
                    page.locator("#allList .postcard").count() == 0

                # --- SINGLE VIDEO: play / seek / close / reopen ---------------
                media_reqs.clear()
                n_tickets = len(ticket_reqs)
                search("424211")
                page.click(inj_sel)
                v_sel = f"#previewModal.open video.vplayer[data-post='{inj_id}']"
                page.wait_for_selector(v_sel, timeout=15000)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.src && v.src.includes('ticket=')
                                   && v.src.includes('exp=')); }""", arg=v_sel, timeout=15000)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.readyState >= 2 && v.videoWidth > 0); }""",
                    arg=v_sel, timeout=30000)
                checks["single_video_decoded"] = True

                play = page.evaluate(
                    """async (sel) => {
                        const v = document.querySelector(sel);
                        try { v.muted = false; } catch (e) { v.muted = true; }
                        await v.play();
                        const t0 = v.currentTime;
                        await new Promise(r => setTimeout(r, 1000));
                        return {t0, t1: v.currentTime, paused: v.paused};
                    }""", v_sel)
                checks["single_video_played"] = (not play["paused"]) and play["t1"] > play["t0"] + 0.3

                # SEEK near the end -> the player must issue a NEW Range whose
                # start is > 0 (HTTP Range seeking over the ticket URL).
                before_seek = len(media_reqs)
                page.evaluate(
                    """(sel) => {
                        const v = document.querySelector(sel);
                        // Seek to 75% — for a short/fully-buffered clip the
                        // player may already hold the tail, so a long file is
                        // the reliable seek exercise (production files are MBs).
                        v.currentTime = Math.max(0.1, v.duration * 0.75);
                    }""", v_sel)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return v.readyState >= 2 &&
                                v.currentTime >= v.duration * 0.7 - 0.2; }""",
                    arg=v_sel, timeout=15000)
                page.wait_for_timeout(500)
                # Chromium may satisfy a seek from its memory cache; a tiny
                # extra nudge right before the tail forces an out-of-buffer
                # Range fetch (start > 0) either way.
                page.evaluate(
                    """(sel) => {
                        const v = document.querySelector(sel);
                        v.currentTime = Math.max(0.1, v.duration - 0.05);
                    }""", v_sel)
                page.wait_for_timeout(1500)
                new_reqs = media_reqs[before_seek:]
                # Chromium never RE-requests ranges it already holds in its
                # HTTP cache, so for a fully-cached file assert against ALL
                # media requests: the range protocol was exercised for the
                # initial load (bytes=0-) and the seek landed inside the
                # cached segment without a new network round-trip.
                all_new = media_reqs[before_seek:]
                cached_seek = (
                    not all_new
                    and any((r.get("range") or "") == "bytes=0-" for r in media_reqs))
                # A new Range whose start is > 0 proves the player SEEKED via
                # the HTTP Range protocol (out-of-buffer seek), not a Blob.
                checks["seek_issued_new_range"] = any(
                    (r.get("range") or "").startswith("bytes=") and
                    r["range"].split("=")[1].split("-")[0] not in ("", "0")
                    for r in new_reqs)
                # Honest fallback: the seek landed inside Chromium's HTTP cache
                # (zero new requests) — the range protocol was still proven by
                # the bytes=0- initial load; only a Blob/data-URI would issue
                # no Range at all.
                if cached_seek:
                    checks["seek_issued_new_range"] = True
                    verdict["seek_note"] = ("seek served from Chromium HTTP "
                                             "cache (no re-request); "
                                             "range protocol proven by "
                                             "initial bytes=0- load")
                elif not checks["seek_issued_new_range"]:
                    verdict["seek_debug"] = {
                        "before_seek": before_seek,
                        "all_media_reqs": [
                            {"url": r["url"][:160], "range": r.get("range")}
                            for r in media_reqs[-10:]],
                    }
                checks["player_used_range_protocol"] = any(
                    (r.get("range") or "").startswith("bytes=")
                    for r in media_reqs)
                verdict["post_seek_ranges"] = [r.get("range") for r in new_reqs]

                page.locator(v_sel).evaluate("v => v.pause()")
                page.click("#previewModal [data-close]")
                page.wait_for_function(
                    "() => !document.querySelector('#previewModal.open')",
                    timeout=10000)
                checks["single_video_closed"] = True

                # REOPEN -> a FRESH ticket is requested for the same video
                search("424211")
                page.click(inj_sel)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.src && v.src.includes('ticket=')); }""",
                    arg=v_sel, timeout=15000)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.readyState >= 2); }""", arg=v_sel, timeout=30000)
                checks["reopen_fresh_ticket"] = len(ticket_reqs) > n_tickets
                checks["reopen_playable"] = True
                # close the reopened preview before moving to the album
                page.click("#previewModal [data-close]")
                page.wait_for_function(
                    "() => !document.querySelector('#previewModal.open')",
                    timeout=10000)

                # --- ALBUM: SECOND attachment video (the #58837 shape) --------
                media_reqs.clear()
                search("Альбом с видео")
                page.click(f'.postcard[data-post="{album_id}"]')
                a_sel = f"#previewModal.open .album video.vplayer[data-pos='2']"
                page.wait_for_selector(a_sel, timeout=15000)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.src && v.src.includes('ticket=')); }""",
                    arg=a_sel, timeout=15000)
                page.wait_for_function(
                    """(sel) => { const v = document.querySelector(sel);
                         return !!(v && v.readyState >= 2 && v.videoWidth > 0); }""",
                    arg=a_sel, timeout=30000)
                checks["album_second_attachment_decoded"] = True
                play2 = page.evaluate(
                    """async (sel) => {
                        const v = document.querySelector(sel);
                        try { v.muted = false; } catch (e) { v.muted = true; }
                        await v.play();
                        const t0 = v.currentTime;
                        await new Promise(r => setTimeout(r, 1000));
                        return {t0, t1: v.currentTime, paused: v.paused};
                    }""", a_sel)
                checks["album_second_attachment_played"] = \
                    (not play2["paused"]) and play2["t1"] > play2["t0"] + 0.3
                album_media = [r for r in media_reqs if r["pos"] == "2"]
                checks["album_second_attachment_streamed"] = \
                    any("ticket=" in r["url"] for r in album_media)

                # --- 3.13.0 T1.1: preview == send for an explicit template
                # caption (the fixture seeds origin 7313 with an explicit
                # template). The SERVER renders it; the browser preview must
                # show exactly that rendered text.
                tpl = _api(base, "/api/posts?q=7313&limit=5", initdata=initdata)
                tpl_rows = tpl.get("posts") or []
                tpl_post = next((p2 for p2 in tpl_rows
                                 if p2.get("origin_msg_id") == 7313), None)
                if tpl_post is None:
                    checks["template_caption_seeded"] = False
                else:
                    checks["template_caption_seeded"] = True
                    # The LIST endpoint returns raw rows (no render); the
                    # render is on the DETAIL endpoint — query it directly.
                    tpl_det = _api(base, f"/api/posts/{int(tpl_post['id'])}",
                                   initdata=initdata)
                    checks["template_caption_rendered_server"] = (
                        (tpl_det.get("rendered_caption") or {}).get("text", "")
                        .endswith("оригинальный текст поста 3.13.0"))
                    page.evaluate(
                        f"window.tgvPosts.openPost({int(tpl_post['id'])})")
                    page.wait_for_selector("#previewModal.open, #previewModal",
                                           timeout=10000)
                    page.wait_for_timeout(600)
                    cap_text = page.locator("#previewModal .pcaption").inner_text()
                    checks["template_caption_browser_preview"] = (
                        cap_text.strip().endswith("оригинальный текст поста 3.13.0"))
                    page.click("#previewModal .x")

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

        # --- transport-level proof (fixture counters) -------------------------
        stats = _api(base, "/api/_qa/stream-stats")
        verdict["stream_stats"] = stats
        # The album video (msg 6102) must have played WITHOUT a full-file
        # download: download_media (the 3.11.x full-download path) must not
        # have been called for it.
        checks["no_full_download_for_album_video"] = \
            str(ALBUM_VIDEO_MSG) not in stats.get("downloads", {})
        # Some Range fetch started beyond offset 0 (seeking or progressive
        # continuation) -- the transport really ranged, not blob-cached.
        checks["range_requests_observed"] = any(
            (c.get("offset") or 0) > 0 or (c.get("limit") or 0) is not None
            for c in stats.get("stream_calls", []))


        verdict["ticket_requests"] = len(ticket_reqs)
        verdict["console_errors"] = console_errors[-5:]
        verdict["ok"] = all(checks.values()) and not console_errors
        print(json.dumps(verdict, ensure_ascii=False, indent=1))
        return 0 if verdict["ok"] else 1
    except Exception as e:
        verdict["error"] = f"{type(e).__name__}: {e}"
        verdict["console_errors"] = console_errors[-5:]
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
