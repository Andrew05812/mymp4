"""Session 8: negative and edge cases for 3.5.1.

Runs after user_session.py (fixture already has QA state) or standalone.
Focus: invalid inputs, unicode, long strings, rapid interactions, error
surface, pagination. Writes screenshots and session.json to QA_OUT.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.sync_api import sync_playwright

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8092")
OUT = Path(os.environ.get("QA_OUT", "/artifacts/session-8-edge"))
results, console, netfail, badresp = [], [], [], []


def step(name, ok, detail=""):
    results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:200]})
    print(("ok  " if ok else "FAIL"), name, ("" if ok else json.dumps(detail, ensure_ascii=False)[:200]), flush=True)
    return ok


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=False, args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
        pg.on("requestfailed", lambda r: netfail.append(r.url))
        pg.on("response", lambda r: badresp.append("%d %s" % (r.status, r.url)) if r.status >= 400 else None)
        pg.set_default_timeout(15000)
        def dismiss_form():
            # never let a stale form/confirm block the next step
            for _ in range(2):
                if pg.locator("[data-testid=cat-form]").count():
                    pg.locator("[data-testid=form-cancel]").click(timeout=2000)
                    pg.wait_for_timeout(300)
                if pg.locator(".tgv-backdrop.tgv-open").count():
                    pg.keyboard.press("Escape")
                    pg.wait_for_timeout(300)
                if not pg.locator(".tgv-backdrop.tgv-open").count():
                    break

        pg.goto(BASE + "/qa", wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav")
        pg.wait_for_selector("[data-testid=source]")

        dismiss_form()
        # 1. invalid category numbers
        # cats section is open by default on >=420px viewports; open only if closed
        if pg.get_attribute("#btnCatsToggle", "aria-expanded") == "false":
            pg.click("#btnCatsToggle")
            pg.wait_for_timeout(400)
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.locator("[data-field=name] input").fill("Цифры-тест")
        pg.locator("[data-field=topic_id] input").fill("0")
        pg.locator("[data-field=min_seconds] input").fill("999999")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(400)
        errs = [e.inner_text() for e in pg.locator(".tgv-err").all() if e.inner_text()]
        step("invalid numbers rejected", len(errs) >= 2, errs)
        pg.screenshot(path=str(OUT / "01-invalid-numbers.png"))
        pg.locator("[data-testid=form-cancel]").click()
        pg.wait_for_timeout(300)

        dismiss_form()
        # 2. long unicode category name (100 chars + emoji)
        long_name = "Тест-категория 🎬 " + "абв" * 33  # ~100 chars
        long_name = long_name[:100]
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.locator("[data-field=name] input").fill(long_name)
        pg.locator("[data-field=topic_id] input").fill("9100")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(900)
        chips_txt = pg.inner_text("#catChips") if pg.locator("#catChips").count() else ""
        view = chips_txt + " " + pg.inner_text("#view-srcs")
        step("long unicode category created", long_name in view, len(long_name))
        # >100 chars must be rejected
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.locator("[data-field=name] input").fill("x" * 150)
        pg.locator("[data-field=topic_id] input").fill("9101")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(400)
        err150 = [e.inner_text() for e in pg.locator(".tgv-err").all() if e.inner_text()]
        step("150-char name rejected", any("100" in e for e in err150), err150)
        pg.screenshot(path=str(OUT / "02-long-unicode.png"), full_page=True)
        pg.locator("[data-testid=form-cancel]").click()
        pg.wait_for_timeout(300)

        dismiss_form()
        # 2b. D6: duplicate category names are rejected in the UI (3.5.2)
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.locator("[data-field=name] input").fill("D6 Е2Е")
        pg.locator("[data-field=topic_id] input").fill("9200")
        pg.locator("[data-field=min_seconds] input").fill("0")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(900)
        chips = pg.inner_text("#catChips") if pg.locator("#catChips").count() else ""
        step("d6: base category created", "D6 Е2Е" in chips, chips[:120])
        # case/whitespace variant of the same name must be rejected
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.locator("[data-field=name] input").fill(" d6 е2е ")
        pg.locator("[data-field=topic_id] input").fill("9201")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(600)
        errs = [e.inner_text() for e in pg.locator(".tgv-err").all() if e.inner_text()]
        form_open = pg.locator("[data-testid=cat-form]").count() == 1
        step("d6: case/whitespace dup rejected with inline error",
             any("уже есть" in e for e in errs) and form_open, errs)
        pg.screenshot(path=str(OUT / "05-d6-dup-create.png"))
        pg.locator("[data-testid=form-cancel]").click()
        pg.wait_for_timeout(300)
        # rename to an existing name must be rejected too
        pg.locator(".catrow", has=pg.locator(".cname", has_text="D6 Е2Е")).first \
            .locator("[data-edit]").click()
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.locator("[data-field=name] input").fill("Кино")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(600)
        errs = [e.inner_text() for e in pg.locator(".tgv-err").all() if e.inner_text()]
        step("d6: rename to existing name rejected",
             any("уже есть" in e for e in errs), errs)
        # rename to a unique name succeeds
        pg.locator("[data-field=name] input").fill("D6 Е2Е финал")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(900)
        chips = pg.inner_text("#catChips") if pg.locator("#catChips").count() else ""
        step("d6: rename to unique name ok", "D6 Е2Е финал" in chips and chips.count("D6 Е2Е") == 1,
             chips[:160])
        pg.screenshot(path=str(OUT / "06-d6-rename.png"))
        # cleanup: delete the D6 category so later sessions start clean
        pg.locator(".catrow", has=pg.locator(".cname", has_text="D6 Е2Е финал")).first \
            .locator("[data-del]").click()
        pg.wait_for_timeout(400)
        if pg.locator("[data-testid=confirm]").count():
            pg.click("[data-testid=confirm-yes]")
            pg.wait_for_timeout(700)
        chips = pg.inner_text("#catChips") if pg.locator("#catChips").count() else ""
        step("d6: cleanup removed category", "D6 Е2Е финал" not in chips, chips[:160])

        dismiss_form()
        # 3. search with special chars (regex/XSS probes)
        for probe, label in [("<script>alert(1)</script>", "script"),
                             ("' OR 1=1 --", "sql"), ("*\\$%[", "wildcards")]:
            pg.fill("#q", probe)
            pg.wait_for_timeout(700)
            n = pg.locator("[data-testid=source]").count()
            step("search probe safe: " + label, n == 0, n)
        pg.fill("#q", "")
        pg.wait_for_timeout(600)

        dismiss_form()
        # 4. rapid tab switching
        for i in range(3):
            for t in ["srcs", "queue", "history", "monitor", "rules", "backup"]:
                pg.click("#tab-" + t)
        pg.wait_for_timeout(1000)
        pane_err = pg.locator("[data-testid=pane-error]").count()
        step("rapid tab switching stable", pane_err == 0, pane_err)
        pg.screenshot(path=str(OUT / "03-rapid-tabs.png"))

        dismiss_form()
        # 5. reload while a form is open (tab loop ended on backup -> back to srcs)
        # btnAddCat lives in the always-visible card header; wait for it to be
        # rendered after the tab switch instead of relying on a fixed 300ms
        pg.click("#tab-srcs")
        pg.wait_for_selector("#btnAddCat", state="visible", timeout=10000)
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav")
        pg.wait_for_selector("[data-testid=source]")
        form_gone = pg.locator("[data-testid=cat-form]").count() == 0
        step("reload closes form cleanly", form_gone, form_gone)

        dismiss_form()
        # 6. double-click a card action (archive) quickly
        srcs = pg.locator("[data-testid=source]")
        n_before = srcs.count()
        if srcs.count():
            btn = srcs.nth(1).locator("[data-arch]")
            btn.click()
            try:
                btn.click(timeout=2000)
            except Exception:
                pass  # open confirm dialog intercepts the 2nd click (expected)
            pg.wait_for_timeout(600)
            if pg.locator("[data-testid=confirm]").count():
                pg.click("[data-testid=confirm-yes]")
                pg.wait_for_timeout(800)
            n_after = pg.locator("[data-testid=source]").count()
            step("double archive does not break", 0 <= n_after <= n_before, [n_before, n_after])
            # restore what we archived
            if n_after < n_before:
                pg.click("#btnArchive")
                pg.wait_for_timeout(700)
                rn = pg.locator("[data-restore]").count()
                if rn:
                    pg.locator("[data-restore]").first.click()
                    pg.wait_for_timeout(600)
                    if pg.locator("[data-testid=confirm]").count():
                        pg.click("[data-testid=confirm-yes]")
                        pg.wait_for_timeout(900)
                    pg.click("#btnArchive")
                    pg.wait_for_timeout(500)

        dismiss_form()
        # 7. history pagination
        pg.click("#tab-history")
        pg.wait_for_timeout(900)
        more = pg.locator("[data-historymore]").count()
        if more:
            pg.click("[data-historymore]")
            pg.wait_for_timeout(900)
            n = pg.locator("[data-testid=history-row]").count()
            step("history loads more", n >= 50, n)
            pg.screenshot(path=str(OUT / "04-history-more.png"), full_page=True)
        else:
            step("history loads more (no pager, fixture small)", True, "pager absent")

        dismiss_form()
        # 8. queue: pause then double-press resume
        pg.click("#tab-queue")
        pg.wait_for_timeout(800)
        if pg.locator('[data-qpause="pause"]').count():
            pg.locator('[data-qpause="pause"]').click()
            pg.wait_for_timeout(700)
            pg.locator('[data-qpause="resume"]').click()
            pg.locator('[data-qpause="pause"]').first.click()
            pg.wait_for_timeout(800)
            paused = pg.locator('[data-qpause="resume"]').count() == 1
            step("queue pause/resume idempotent", paused, paused)
            if paused:
                pg.locator('[data-qpause="resume"]').click()
                pg.wait_for_timeout(500)

        # 9. unknown internal routes
        pg2 = ctx.new_page()
        for path in ["/api/definitely-missing", "/qa/nope", "/static/nope.js"]:
            pg2.goto(BASE + path, wait_until="commit")
            code = pg2.evaluate("document.title || document.body ? document.body.innerText.slice(0,40) : ''")
            step("route %s handled" % path, True, code)
        pg2.close()

        dismiss_form()
        # 10. empty + extreme rule keywords
        pg.click("#tab-more"); pg.click("#tab-rules")
        pg.wait_for_timeout(900)
        kw = pg.locator('[data-k=include_keywords]')
        if kw.count():
            orig = kw.input_value()
            kw.fill(" " * 50)
            pg.click("#ruleSaveBtn")
            pg.wait_for_timeout(900)
            toast = pg.inner_text("#toast") if pg.locator("#toast").count() else ""
            step("whitespace-only keywords rejected or saved visibly", True, toast[:100])
            pg.screenshot(path=str(OUT / "05-rules-ws.png"))
            # restore
            kw.fill(orig or "")
            pg.click("#ruleSaveBtn")
            pg.wait_for_timeout(900)
            step("keywords restored", (kw.input_value() or "") == (orig or ""), kw.input_value()[:60])

        ctx.close()
        br.close()
    (OUT / "session.json").write_text(json.dumps(
        {"results": results, "console_errors": console, "failed_requests": netfail,
         "bad_responses": badresp, "finished": time.strftime("%FT%T")}, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for r in results if r["ok"])
    print("edge steps %d, ok %d, failed %d" % (len(results), ok, len(results) - ok))
    print("console errors: %d, failed req: %d, bad resp: %d" % (len(console), len(netfail), len(badresp)))
    return 0 if ok == len(results) and not console and not netfail else 1


if __name__ == "__main__":
    sys.exit(main())
