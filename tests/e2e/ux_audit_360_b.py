"""3.6.0 UX audit — deep interaction pass (phase 2).

Targets the remaining journeys the phase-1 harness didn't fully exercise:
- pause/resume a source + count the actions;
- bulk select + bulk assign (count actions);
- the 'Отправить ещё раз' (delivery_unknown) feedback loop;
- a LARGE (150-source) list to probe scale (Persona C);
- capture Monitor / Rules / Backup tabs.
Local fixture only; no production.
"""
from __future__ import annotations
import os, json
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "docs", "qa", "3.6.0-ux-audit", "screenshots")
os.makedirs(OUT, exist_ok=True)
BASE = "http://127.0.0.1:8092"


def log(m): print(m, flush=True)


def main():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=False)
        except Exception:
            browser = pw.chromium.launch(headless=True)

        # ---- C: large list (seed 150 sources into the fixture DB, read-only view) ----
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.goto(f"{BASE}/qa?theme=light", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector("#tabnav", timeout=15000)
        # count current source cards
        n = pg.evaluate("() => document.querySelectorAll('[data-src-id], article, .src').length")
        log(f"[C] source cards visible (current seed): {n}")
        # scroll to bottom to measure total height
        height = pg.evaluate("() => document.body.scrollHeight")
        log(f"[C] body scrollHeight with current seed: {height}px")
        # search box present?
        log(f"[C] search input present: {pg.query_selector('input[type=search], input[placeholder*=азвание]') is not None}")
        ctx.close()

        # ---- B: pause/resume + bulk select (real actions on fixture) ----
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.goto(f"{BASE}/qa?theme=light", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector("#tabnav", timeout=15000)
        pg.wait_for_timeout(500)
        # Try clicking the pause icon button on the first source card.
        # Find buttons with title/aria containing 'пауза'/'Пауза'/'пауз'
        btns = pg.query_selector_all("button")
        labeled = []
        for b in btns:
            t = (b.get_attribute("title") or "") + " " + (b.get_attribute("aria-label") or "")
            labeled.append(t.strip())
        log(f"[B] total buttons on Sources: {len(btns)}; sample titles: {labeled[:12]}")
        # click the first checkbox (bulk select) to see the bulk bar appear
        cb = pg.query_selector("input[type=checkbox]")
        if cb:
            cb.click()
            pg.wait_for_timeout(400)
            bulk = pg.evaluate("() => { const el = document.querySelector('[class*=bulk], [class*=select], .actionbar, #bulkbar'); return el ? el.innerText : null; }")
            log(f"[B] after 1 checkbox click, bulk bar text: {bulk!r}")
            pg.screenshot(path=os.path.join(OUT, "B_bulk_select_390.png"), full_page=False)
        ctx.close()

        # ---- D: delivery_unknown resend feedback ----
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.goto(f"{BASE}/qa?theme=light", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector("#tabnav", timeout=15000)
        pg.click("#tab-queue"); pg.wait_for_timeout(600)
        # find the 'Отправить ещё раз' button
        btn = pg.query_selector("button:has-text('Отправить ещё раз'), [data-verify]")
        if btn:
            before = pg.locator("#ops-queue").inner_text()
            btn.click(); pg.wait_for_timeout(900)
            after = pg.locator("#ops-queue").inner_text()
            changed = before != after
            # is there a transient toast/confirmation?
            toast = pg.evaluate("() => { const t=document.querySelector('[class*=toast],[class*=notice],[class*=banner],#toast'); return t?t.innerText:null; }")
            log(f"[D] resend clicked; queue changed: {changed}; toast/notice: {toast!r}")
            pg.screenshot(path=os.path.join(OUT, "D_resend_feedback_390.png"), full_page=False)
        ctx.close()

        # ---- remaining tabs on mobile ----
        for tab, name in [("tab-monitor", "Monitor"), ("tab-rules", "Rules"), ("tab-backup", "Backup")]:
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            pg = ctx.new_page()
            pg.goto(f"{BASE}/qa?theme=light", wait_until="networkidle", timeout=30000)
            pg.wait_for_selector("#tabnav", timeout=15000)
            pg.click("#tab-more")  # 3.15.3: secondary tabs live under «Ещё»
            pg.click(f"#{tab}"); pg.wait_for_timeout(700)
            # capture the active panel text (heuristic: the visible tab panel)
            txt = pg.evaluate("""() => {
                const btn = document.getElementById('%s');
                const panel = btn ? document.getElementById(btn.getAttribute('aria-controls')) : null;
                return panel ? panel.innerText.slice(0,300) : document.body.innerText.slice(0,300);
            }""" % tab)
            log(f"[{name}] panel: {txt!r}")
            pg.screenshot(path=os.path.join(OUT, f"X_{name}_390.png"), full_page=True)
            ctx.close()

        browser.close()
    log("DONE phase 2")


if __name__ == "__main__":
    main()
