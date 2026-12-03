"""Interactive "real user" session in the visible QA browser.

Runs inside the qa-browser container (Xvfb + noVNC): opens the Mini App in
headed Chromium like a person would, walks every pane, presses controls,
fills the category form, reloads mid-action and screenshots every screen.
Video + trace + console/network logs are saved for review.

    docker exec qa-qa-browser-1 python3 /work/tests/e2e/manual_session.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.sync_api import sync_playwright

import telegram_mock

BASE = os.environ.get("QA_APP_URL", "http://127.0.0.1:8092")
OUT = Path(os.environ.get("QA_OUT", "/artifacts/session-1"))
TABS = ["srcs", "queue", "history", "monitor", "rules", "backup"]
INIT = os.environ.get("QA_INITDATA", "")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    console, netfail, badresp = [], [], []
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=False, args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844},
                             record_video_dir=str(OUT / "video"),
                             record_video_size={"width": 390, "height": 844})
        ctx.tracing.start(screenshots=True, snapshots=True)
        pg = ctx.new_page()
        pg.on("console", lambda m: console.append(m.type + ": " + m.text)
              if m.type == "error" else None)
        pg.on("requestfailed", lambda r: netfail.append(r.url))
        pg.on("response", lambda r: badresp.append("%d %s" % (r.status, r.url))
              if r.status >= 400 else None)
        # Only override the SDK when explicit initData is provided; /qa already
        # injects a properly signed Telegram mock, empty initData caused 401s.
        if INIT:
            pg.add_init_script(telegram_mock.mock_js("light", INIT))
        pg.goto(BASE + "/qa", wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav", timeout=15000)

        pg.screenshot(path=str(OUT / "01-sources.png"), full_page=True)
        pg.fill("#q", "Кино"); pg.wait_for_timeout(500)
        pg.screenshot(path=str(OUT / "02-search.png"))
        pg.fill("#q", ""); pg.wait_for_timeout(400)
        pg.click("#btnFilters"); pg.wait_for_timeout(400)
        pg.screenshot(path=str(OUT / "03-filters.png"))
        pg.click("#btnFilters"); pg.wait_for_timeout(300)
        pg.click("#btnCatsToggle"); pg.wait_for_timeout(500)
        pg.screenshot(path=str(OUT / "04-categories.png"), full_page=True)
        pg.click("#btnAddCat"); pg.wait_for_timeout(450)
        pg.screenshot(path=str(OUT / "05-cat-form.png"))
        pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
        for i, tab in enumerate(TABS[1:], start=6):
            pg.click("#tab-" + tab); pg.wait_for_timeout(800)
            pg.screenshot(path=str(OUT / ("%02d-%s.png" % (i, tab))), full_page=True)
        pg.click("#tab-srcs"); pg.wait_for_timeout(400)
        pg.click("#btnRefresh"); pg.click("#btnRefresh"); pg.wait_for_timeout(600)
        pg.reload(wait_until="domcontentloaded"); pg.wait_for_timeout(900)
        pg.screenshot(path=str(OUT / "12-after-reload.png"), full_page=True)
        pg2 = ctx.new_page()
        if INIT:
            pg2.add_init_script(telegram_mock.mock_js("dark", INIT))
        pg2.goto(BASE + "/qa", wait_until="domcontentloaded")
        pg2.wait_for_selector("#tabnav", timeout=15000)
        pg2.screenshot(path=str(OUT / "13-dark-srcs.png"), full_page=True)
        pg2.click("#tab-queue"); pg2.wait_for_timeout(700)
        pg2.screenshot(path=str(OUT / "14-dark-queue.png"), full_page=True)
        pg2.close()

        ctx.tracing.stop(path=str(OUT / "trace.zip"))
        video = pg.video.path()
        ctx.close()
        br.close()
    (OUT / "session.json").write_text(json.dumps(
        {"console_errors": console, "failed_requests": netfail, "bad_responses": badresp,
         "finished": time.strftime("%FT%T")}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("console errors: %d, failed requests: %d" % (len(console), len(netfail)))
    print("video:", video)
    print("done ->", OUT)


if __name__ == "__main__":
    main()
