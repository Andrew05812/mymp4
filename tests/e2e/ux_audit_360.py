"""3.6.0 UX audit — interactive browser harness (Windows, local fixture only).

Loads the mymp4 Mini App from the local QA fixture, captures real screenshots
at multiple viewports, and walks the user journeys (personas A-E). Produces
screenshots in docs/qa/3.6.0-ux-audit/screenshots and prints interaction logs.
This is a READ/INSPECT harness: it interacts with the UI but only against the
isolated fixture (no production, no real Telegram).
"""
from __future__ import annotations
import os, sys, json, time

BASE = "http://127.0.0.1:8092"
# repo root = two levels up from tests/e2e/
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "docs", "qa", "3.6.0-ux-audit", "screenshots")
os.makedirs(OUT, exist_ok=True)

VIEWPORTS = [
    ("320x640", 320, 640),
    ("360x800", 360, 800),
    ("390x844", 390, 844),
    ("430x932", 430, 932),
    ("768x1024", 768, 1024),
    ("1366x768", 1366, 768),
    ("1920x1080", 1920, 1080),
]


def shot(page, name):
    p = os.path.join(OUT, name)
    page.screenshot(path=p, full_page=True)
    return name


def load(page, theme="light"):
    page.goto(f"{BASE}/qa?theme={theme}", wait_until="networkidle", timeout=30000)
    page.wait_for_selector("#tabnav", timeout=15000)
    page.wait_for_timeout(500)


def topbar(page):
    """Return the top-bar / stat text to log app state."""
    return page.evaluate("""() => {
        const t = document.body.innerText.slice(0, 600);
        const conn = document.querySelector('[class*=conn], .status, #status');
        return { text: t, conn: conn ? conn.innerText : null };
    }""")


def log(msg):
    print(msg, flush=True)


def main():
    from playwright.sync_api import sync_playwright
    report = {"journeys": [], "visual": [], "notes": []}
    with sync_playwright() as pw:
        # HEADLESS=False for real visual inspection; fall back to headless if no display
        try:
            browser = pw.chromium.launch(headless=False, args=["--no-sandbox"])
            mode = "headed"
        except Exception as e:
            browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
            mode = "headless"
        log(f"BROWSER MODE: {mode}")

        # ---------- Persona A: first look (Sources, onboarding) ----------
        for name, w, h in VIEWPORTS:
            ctx = browser.new_context(viewport={"width": w, "height": h},
                                      device_scale_factor=2 if w < 500 else 1)
            pg = ctx.new_page()
            load(pg)
            st = topbar(pg)
            log(f"[A] {name} topbar: {st['text'][:200]!r}")
            shot(pg, f"A_sources_{name}.png")
            # horizontal overflow check
            overflow = pg.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            log(f"[A] {name} horiz-overflow px: {overflow}")
            if overflow > 1:
                report["visual"].append({"screen": name, "issue": f"horizontal overflow {overflow}px", "tab": "srcs"})
            ctx.close()

        # ---------- Persona B: source management (search / pause / resume) ----------
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        load(pg)
        log("[B] Sources loaded. Interacting...")
        # find a search box
        search = pg.query_selector("input[type=search], input[placeholder*=оиск], input[placeholder*=ID]")
        if search:
            search.fill("Кино")
            pg.wait_for_timeout(400)
            visible = pg.evaluate("() => Array.from(document.querySelectorAll('[data-src-id], .src, article')).map(e=>e.innerText).filter(Boolean).join(' | ').slice(0,300)")
            log(f"[B] after search 'Кино': {visible!r}")
            shot(pg, "B_source_search_390.png")
            search.fill("")
        # try to find a pause control on a source card
        pause_btn = pg.query_selector("button[title*=ауза], button[aria-label*=ауза], [data-action=pause], .src button")
        if pause_btn:
            log(f"[B] found a source action button: {pause_btn.get_attribute('title') or pause_btn.inner_text()!r}")
            shot(pg, "B_source_card_390.png")
        ctx.close()

        # ---------- Persona D: queue + delivery_unknown ----------
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        load(pg)
        pg.click("#tab-queue"); pg.wait_for_timeout(600)
        qtext = pg.locator("#ops-queue").inner_text()
        log(f"[D] Queue text (first 400): {qtext[:400]!r}")
        shot(pg, "D_queue_390.png")
        # look for delivery_unknown + "Отправить ещё раз"
        has_unknown = "Доставка неясна" in qtext
        has_resend = "Отправить ещё раз" in qtext
        log(f"[D] delivery_unknown shown: {has_unknown}; 'Отправить ещё раз' present: {has_resend}")
        if has_unknown:
            # click the resend button and observe feedback (does it confirm?)
            btn = pg.query_selector("[data-verify]")
            if btn:
                btn.click(); pg.wait_for_timeout(700)
                after = pg.locator("#ops-queue").inner_text()
                log(f"[D] after clicking resend, queue changed: {after[:200]!r}")
                shot(pg, "D_queue_after_resend_390.png")
        ctx.close()

        # ---------- Persona D: History ----------
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        load(pg)
        pg.click("#tab-history"); pg.wait_for_timeout(600)
        htext = pg.locator("#ops-history").inner_text()
        log(f"[D] History text (first 400): {htext[:400]!r}")
        shot(pg, "D_history_390.png")
        # try the "Только проблемы" filter
        prob = pg.query_selector("[data-historymore], button")
        ctx.close()

        # ---------- Persona E: error / loading (simulate slow/failed API) ----------
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        # route a fetch to fail, then load
        pg.route("**/api/**", lambda r: r.abort("failed"))
        try:
            pg.goto(f"{BASE}/qa?theme=light", wait_until="domcontentloaded", timeout=20000)
            pg.wait_for_timeout(1500)
            etext = pg.evaluate("() => document.body.innerText.slice(0,400)")
            log(f"[E] with all API failing, body: {etext!r}")
            shot(pg, "E_api_error_390.png")
        except Exception as e:
            log(f"[E] load with API fail: {e}")
        pg.unroute("**/api/**")
        ctx.close()

        browser.close()

    with open(os.path.join(os.path.dirname(OUT), "audit-raw.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    log(f"\nScreenshots saved to {OUT}")
    log(json.dumps(report, ensure_ascii=False, indent=2)[:2000])


if __name__ == "__main__":
    main()
