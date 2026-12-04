"""Interactive user-flow session (3.5.4) -- real actions on the real app.

Exercises search, source pause (via its modal), resume, category creation and
filters exactly the way a user would. Each step is isolated in try/except so a
single failure cannot mask the rest. Records functional bugs: console errors,
failed requests, 5xx, missing state changes, leftover modals, stuck spinners.
"""
from __future__ import annotations
import argparse, json, os, sys, traceback
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8091")
STEPS = []
def step(name, ok, detail=""):
    STEPS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:220]})
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)[:120]) if detail else ""))

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="docs/qa/3.5.4/interactive")
    a = ap.parse_args(); out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    errs, failed_reqs, bad_http = [], [], []
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True)
        ctx = br.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)[:160]))
        pg.on("requestfailed", lambda r: failed_reqs.append(r.url.split("?")[0]))
        pg.on("response", lambda r: bad_http.append(r.url.split("?")[0]) if r.status >= 500 else None)
        pg.goto(BASE + "/qa?theme=light"); pg.wait_for_selector("#tabnav", timeout=15000); pg.wait_for_timeout(800)

        def cards(): return pg.evaluate("() => Array.from(document.querySelectorAll('.src')).map(c => (c.querySelector('.name')||{}).textContent)")
        def toast(): return pg.evaluate("() => {const t=document.querySelector('.toast'); return t ? t.textContent : null}")
        def open_sheet(): return pg.evaluate("() => !!document.querySelector('.tgv-sheet, .tgv-backdrop.tgv-open')")
        def esc_close():
            for _ in range(3):
                if not open_sheet(): break
                pg.keyboard.press("Escape"); pg.wait_for_timeout(250)

        def cards(): return pg.evaluate("() => Array.from(document.querySelectorAll('.src')).map(c => (c.querySelector('.name')||{}).textContent)")

        # 1 initial
        try:
            n0 = pg.evaluate("() => document.querySelectorAll('.src').length")
            step("initial sources render", n0 >= 5, f"n={n0}")
        except Exception as e: step("initial sources render", False, str(e)[:120])

        # 2 search filter
        try:
            pg.fill("#q", "природ"); pg.wait_for_timeout(500)
            total = pg.evaluate("() => document.querySelectorAll('.src').length")
            found = [t for t in cards() if t and "Природа" in t]
            step("search 'природ' -> exactly Природа 4K", total == 1 and len(found) == 1, f"total={total}")
            pg.screenshot(path=str(out / "search-filtered.png"))
            pg.fill("#q", "zzzz"); pg.wait_for_timeout(500)
            e_total = pg.evaluate("() => document.querySelectorAll('.src').length")
            body = pg.evaluate("() => document.body.innerText")
            step("search no-match -> empty state", e_total == 0 and ("ничего" in body.lower() or "не найд" in body.lower() or "нет " in body.lower()), f"total={e_total}")
            pg.screenshot(path=str(out / "search-empty.png"))
            pg.fill("#q", ""); pg.wait_for_timeout(400)
        except Exception as e: step("search", False, str(e)[:160])

        # 3 pause source 1012 via modal
        try:
            if pg.locator('[data-pause="1012"]').count():
                pg.click('[data-pause="1012"]'); pg.wait_for_timeout(500)
                step("pause modal opens for 1012", pg.locator("[data-testid='form-submit']").count() >= 1 and open_sheet(), f"sheet={open_sheet()}")
                pg.screenshot(path=str(out / "pause-modal.png"))
                pg.click("[data-testid='form-submit']"); pg.wait_for_timeout(900)
                badge = pg.evaluate("() => {const b=document.querySelector('[data-paused=\"1012\"]'); return b ? b.textContent : null}")
                step("pause 1012 -> badge appears", bool(badge), f"badge={badge!r} toast={toast()!r}")
                pg.screenshot(path=str(out / "src-1012-paused.png"))
            else:
                step("pause 1012 -> button present", False, "no [data-pause=1012]")
        except Exception as e:
            step("pause 1012", False, str(e)[:160]); esc_close()

        # 4 resume paused source 1008
        try:
            esc_close()
            pg.wait_for_timeout(200)
            if pg.locator('[data-resume="1008"]').count():
                pg.click('[data-resume="1008"]'); pg.wait_for_timeout(900)
                badge = pg.evaluate("() => {const b=document.querySelector('[data-paused=\"1008\"]'); return b ? b.textContent : null}")
                step("resume 1008 -> badge gone", badge is None, f"badge={badge!r} toast={toast()!r}")
                pg.screenshot(path=str(out / "src-1008-resumed.png"))
            else:
                step("resume 1008 -> button present", False, "no [data-resume=1008]")
        except Exception as e:
            step("resume 1008", False, str(e)[:160]); esc_close()

        # 5 category creation (form must close after submit)
        try:
            esc_close(); pg.wait_for_timeout(200)
            before = pg.evaluate("() => document.querySelectorAll('.catrow').length")
            pg.click("#btnAddCat"); pg.wait_for_timeout(500)
            step("category form opens", open_sheet() and pg.locator("[data-testid='form-submit']").count() >= 1)
            pg.screenshot(path=str(out / "cat-form.png"))
            pg.fill(".tgv-field[data-field='name'] input", "УКС Тест"); pg.wait_for_timeout(120)
            pg.fill(".tgv-field[data-field='topic_id'] input", "777")
            pg.click("[data-testid='form-submit']"); pg.wait_for_timeout(900)
            after = pg.evaluate("() => document.querySelectorAll('.catrow').length")
            row = pg.evaluate("() => {const r=[...document.querySelectorAll('.catrow')].find(r=>(r.textContent||'').includes('УКС Тест')); return r?r.textContent.slice(0,60):null}")
            step("create category 'УКС Тест' persists", after == before + 1 and row, f"before={before} after={after}")
            step("category form closed after submit", not open_sheet(), f"sheet_open={open_sheet()}")
            pg.screenshot(path=str(out / "cat-created.png"))
        except Exception as e:
            step("category create", False, str(e)[:160]); esc_close()

        # 6 filters open then close via Escape
        try:
            esc_close(); pg.wait_for_timeout(200)
            pg.locator('.searchrow button').last.click(); pg.wait_for_timeout(400)
            f_open = pg.evaluate("() => !!document.querySelector('.filters.open')")
            step("filters panel opens", f_open)
            pg.screenshot(path=str(out / "filters-open.png"))
            pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
        except Exception as e: step("filters", False, str(e)[:160])

        # 7 rapid tab switching
        try:
            esc_close()
            for tab in ["queue", "srcs", "history", "monitor", "srcs"]:
                pg.click("#tab-" + tab); pg.wait_for_timeout(250)
            stuck = pg.evaluate("() => document.querySelectorAll('.spin').length")
            step("rapid tab switching, no stuck spinner", stuck == 0, f"spin={stuck}")
        except Exception as e: step("rapid tabs", False, str(e)[:160])

        br.close()
    result = {"steps": STEPS, "console_errors": errs[:10], "failed_requests": failed_reqs[:10], "http5xx": bad_http[:10]}
    (out / "interactive.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for s in STEPS if s["ok"])
    print(json.dumps({"ok": ok, "total": len(STEPS), "console_errors": len(errs),
                      "failed_requests": len(failed_reqs), "http5xx": len(bad_http)}, ensure_ascii=False))

if __name__ == "__main__":
    main()
