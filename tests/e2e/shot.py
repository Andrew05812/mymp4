"""Focused screenshot capture for manual visual UX review (3.5.4).

Navigates to the fixture /qa endpoint and relies on the fixture's inline
Telegram mock (signed initData) for auth -- so the REAL authenticated app is
rendered. No add_init_script shadowing. Headless Chromium (real rendering).
"""
from __future__ import annotations
import argparse, json, os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8091")
TABS = ["srcs", "queue", "history", "monitor", "rules", "backup"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/qa/3.5.4/visual")
    ap.add_argument("--width", type=int, default=390)
    ap.add_argument("--height", type=int, default=844)
    ap.add_argument("--theme", default="light")
    ap.add_argument("--tabs", nargs="*", default=TABS)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    errs, failed_reqs = [], []
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True)
        ctx = br.new_context(viewport={"width": a.width, "height": a.height})
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)[:160]))
        pg.on("requestfailed", lambda r: failed_reqs.append(r.url.split("?")[0]))
        pg.goto(BASE + f"/qa?theme={a.theme}")
        pg.wait_for_selector("#tabnav", timeout=15000)
        pg.wait_for_timeout(900)
        # capture auth state
        auth = pg.evaluate("() => ({initLen: (window.Telegram?.WebApp?.initData||'').length, "
                           "scheme: window.Telegram?.WebApp?.colorScheme})")
        for tab in a.tabs:
            pg.click("#tab-" + tab); pg.wait_for_timeout(750)
            name = f"{a.width}x{a.height} {a.theme} {tab}" + (f" {a.tag}" if a.tag else "")
            safe = name.replace(" ", "_")
            pg.screenshot(path=str(out / (safe + ".png")), full_page=True)
        br.close()
    print(json.dumps({"auth": auth, "pageerrors": errs[:8], "failed_reqs": failed_reqs[:8]},
                     ensure_ascii=False))

if __name__ == "__main__":
    main()
