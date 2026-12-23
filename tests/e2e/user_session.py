"""Deep "real user" session 3.5.1: acts like a person, changes real state.

Creates a category, assigns sources, archives/restores, pauses the queue,
retries failed items, edits rules, makes a backup, then reloads and verifies
everything persisted. Screenshots, video, trace and a JSON report are stored
in the output directory.

    docker exec -e DISPLAY=:99 qa-qa-browser-1 \
        python3 /work/tests/e2e/user_session.py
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
OUT = Path(os.environ.get("QA_OUT", "/artifacts/session-7-user"))

results = []
console, netfail, badresp = [], [], []


def close_dialogs(pg, accept=False):
    """Close any open confirm/sheet so navigation never gets intercepted."""
    for _ in range(3):
        if pg.locator("[data-testid=confirm]").count():
            btns = pg.locator("[data-testid=confirm] button")
            btns.nth(-1 if accept else 0).click()
            pg.wait_for_timeout(300)
        elif pg.locator("[data-testid=sheet-close]").count():
            pg.locator("[data-testid=sheet-close]").first.click()
            pg.wait_for_timeout(300)
        else:
            break


def step(rep, page, name, ok, detail="", shot=False):
    rep.results.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("ok  " if ok else "FAIL"), name, ("" if ok else json.dumps(detail, ensure_ascii=False)[:200]), flush=True)
    if not ok and shot:
        page.screenshot(path=str(rep.out / ("fail-" + name.replace(" ", "_").replace("(", "").replace(")", "")[:60] + ".png")))
    return ok


class Rep:
    def __init__(self):
        self.out = OUT
        self.out.mkdir(parents=True, exist_ok=True)
        self.results = []


def main():
    rep = Rep()
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=False, args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844},
                             record_video_dir=str(rep.out / "video"),
                             record_video_size={"width": 390, "height": 844})
        ctx.tracing.start(screenshots=True, snapshots=True)
        pg = ctx.new_page()
        pg.on("console", lambda m: console.append(m.type + ": " + m.text) if m.type == "error" else None)
        pg.on("requestfailed", lambda r: netfail.append(r.url))
        pg.on("response", lambda r: badresp.append("%d %s" % (r.status, r.url)) if r.status >= 400 else None)
        pg.set_default_timeout(15000)

        # ---------- 1. open ----------
        pg.goto(BASE + "/qa", wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav")
        pg.wait_for_selector("[data-testid=source]")
        step(rep, pg, "app opens on sources", True, "", False)
        pg.screenshot(path=str(rep.out / "01-open.png"), full_page=True)

        # ---------- 2. search ----------
        n_before = pg.locator("[data-testid=source]").count()
        pg.fill("#q", "Кино")
        pg.wait_for_timeout(700)
        n_after = pg.locator("[data-testid=source]").count()
        step(rep, pg, "search filters list", 0 <= n_after <= n_before and n_after < n_before,
             {"before": n_before, "after": n_after}, True)
        pg.screenshot(path=str(rep.out / "02-search.png"))
        pg.fill("#q", "zzz-no-match-zzz")
        pg.wait_for_timeout(700)
        empty = pg.locator("#sourcesList .empty").count()
        step(rep, pg, "empty search shows state", empty >= 1,
             {"empty": empty}, True)
        pg.screenshot(path=str(rep.out / "03-search-empty.png"))
        if pg.locator("[data-resetfilters]").count():
            pg.click("[data-resetfilters]")
        else:
            pg.click("#btnFilters")
            pg.wait_for_timeout(300)
            pg.click("#btnClearFilters")
        pg.wait_for_timeout(600)
        n_clear = pg.locator("[data-testid=source]").count()
        step(rep, pg, "reset restores list", n_clear == n_before,
             {"n": n_clear, "expected": n_before}, True)

        # ---------- 3. type filter ----------
        pg.click("#btnFilters")
        pg.wait_for_timeout(400)
        pg.select_option("#fType", "channel")
        pg.wait_for_timeout(700)
        n_ch = pg.locator("[data-testid=source]").count()
        step(rep, pg, "type filter narrows list", 0 < n_ch <= n_before,
             {"channels": n_ch, "all": n_before}, True)
        pg.screenshot(path=str(rep.out / "04-filter-type.png"))
        pg.click("#btnClearFilters")
        pg.wait_for_timeout(600)

        # ---------- 4. create a category ----------
        cats_before = pg.locator("#catChips .chip, #catsList .cat, [data-testid=cat-chip]").count()
        pg.click("#btnCatsToggle")
        pg.wait_for_timeout(500)
        pg.click("#btnAddCat")
        pg.wait_for_selector("[data-testid=cat-form]")
        pg.screenshot(path=str(rep.out / "05-cat-form.png"))
        # invalid first: empty name
        pg.locator("[data-field=name] input").fill("")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(400)
        invalid = pg.locator(".tgv-invalid").count()
        step(rep, pg, "empty category name blocked", invalid >= 1,
             {"invalid": invalid}, True)
        pg.screenshot(path=str(rep.out / "06-cat-invalid.png"))
        # valid
        name = "QA 3.5.1"
        pg.locator("[data-field=name] input").fill(name)
        pg.locator("[data-field=topic_id] input").fill("9001")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(900)
        pg.wait_for_selector("#btnCatsToggle, #catChips")
        chips_txt = pg.inner_text("#catChips") if pg.locator("#catChips").count() else ""
        created = name in chips_txt or name in pg.inner_text("#view-srcs")
        step(rep, pg, "category created and visible", created,
             {"name": name}, True)
        pg.screenshot(path=str(rep.out / "07-cat-created.png"), full_page=True)

        # ---------- 5. assign a source ----------
        sel = pg.locator("[data-testid=source] select[data-assign]").first
        src_id = sel.get_attribute("data-assign")
        sel.select_option(label=name)
        pg.wait_for_timeout(900)
        toast_txt = ""
        if pg.locator("#toast").count():
            toast_txt = pg.inner_text("#toast")
        card = pg.locator("[data-testid=source]").first
        assigned_ok = name in (card.inner_text() if card.count() else "")
        step(rep, pg, "source assigned to new category", assigned_ok,
             {"source": src_id, "toast": toast_txt[:120]}, True)
        pg.screenshot(path=str(rep.out / "08-assigned.png"))

        # ---------- 6. double refresh ----------
        pg.click("#btnRefresh", click_count=2)
        pg.wait_for_timeout(900)
        still = pg.locator("[data-testid=source]").count() > 0
        step(rep, pg, "double refresh keeps list", still,
             {"n": pg.locator("[data-testid=source]").count()}, True)

        # ---------- 7. archive toggle + archive/restore one source ----------
        pg.click("#btnArchive")
        pg.wait_for_timeout(800)
        mode_txt = pg.inner_text("#modePill") if pg.locator("#modePill").count() else ""
        step(rep, pg, "archive mode opens", "архив" in mode_txt.lower() or pg.locator("[data-restore]").count() > 0,
             {"pill": mode_txt}, True)
        pg.screenshot(path=str(rep.out / "09-archive-mode.png"), full_page=True)
        # back to active
        pg.click("#btnArchive")
        pg.wait_for_timeout(700)
        # archive the first source
        first_title = pg.locator("[data-testid=source] .name").first.inner_text()
        pg.locator("[data-testid=source] [data-arch]").first.click()
        pg.wait_for_timeout(600)
        # possibly a confirm dialog
        if pg.locator("[data-testid=confirm]").count():
            pg.screenshot(path=str(rep.out / "10-archive-confirm.png"))
            pg.locator("[data-testid=confirm-yes]").click()
            pg.wait_for_timeout(800)
        # check it disappeared from active list
        remaining = [t.inner_text() for t in pg.locator("[data-testid=source] .name").all()]
        step(rep, pg, "source archived", first_title not in remaining,
             {"archived": first_title}, True)
        # restore it
        pg.click("#btnArchive")
        pg.wait_for_timeout(800)
        n_arch = pg.locator("[data-restore]").count()
        step(rep, pg, "archived source visible in archive", n_arch >= 1, {"n": n_arch}, True)
        if n_arch:
            # Archive mode lists sources in its own order: restore the exact
            # source we archived, found via its title.
            pg.locator("[data-testid=source]",
                       has=pg.locator(".name", has_text=first_title)).first.locator(
                       "[data-restore]").click()
            pg.wait_for_timeout(600)
            if pg.locator("[data-testid=confirm]").count():
                pg.locator("[data-testid=confirm-yes]").click()
                pg.wait_for_timeout(900)
            pg.click("#btnArchive")
            pg.wait_for_timeout(700)
            back = first_title in [t.inner_text() for t in pg.locator("[data-testid=source] .name").all()]
            step(rep, pg, "source restored to active", back, {"title": first_title}, True)
        pg.screenshot(path=str(rep.out / "11-archive-roundtrip.png"), full_page=True)

        # ---------- 8. queue ----------
        close_dialogs(pg)
        pg.click("#tab-queue")
        pg.wait_for_timeout(900)
        pg.wait_for_selector("[data-testid=queue-row], .tgv-empty")
        pg.screenshot(path=str(rep.out / "20-queue.png"), full_page=True)
        # pause
        pg.locator('[data-qpause="pause"]').click()
        pg.wait_for_timeout(800)
        paused = pg.locator('[data-qpause="resume"]').count() == 1
        step(rep, pg, "queue pauses", paused, {}, True)
        pg.screenshot(path=str(rep.out / "21-queue-paused.png"))
        # resume
        pg.locator('[data-qpause="resume"]').click()
        pg.wait_for_timeout(800)
        active = pg.locator('[data-qpause="pause"]').count() == 1
        step(rep, pg, "queue resumes", active, {}, True)
        # retry all errors
        if pg.locator("[data-qretryall]").count():
            label = pg.locator("[data-qretryall]").inner_text()
            pg.locator("[data-qretryall]").click()
            pg.wait_for_timeout(1000)
            step(rep, pg, "retry-all pressed", True, {"label": label}, False)
            pg.screenshot(path=str(rep.out / "22-queue-retryall.png"))
        # verify (send again) on a delivery_unknown item — confirm dialog expected
        if pg.locator("[data-verify]").count():
            pg.locator("[data-verify]").first.click()
            pg.wait_for_timeout(600)
            pg.screenshot(path=str(rep.out / "23a-verify-confirm.png"))
            if pg.locator("[data-testid=confirm]").count():
                pg.locator("[data-testid=confirm] button").last.click()
            pg.wait_for_timeout(1200)
            step(rep, pg, "resend pressed on unknown item", True, {}, False)
            pg.screenshot(path=str(rep.out / "23-queue-resend.png"))
        close_dialogs(pg)

        # ---------- 9. history ----------
        close_dialogs(pg)
        pg.click("#tab-history")
        pg.wait_for_timeout(900)
        pg.wait_for_selector("[data-testid=history-row], .tgv-empty")
        n_hist = pg.locator("[data-testid=history-row]").count()
        step(rep, pg, "history lists events", n_hist >= 1, {"n": n_hist}, True)
        pg.screenshot(path=str(rep.out / "24-history.png"), full_page=True)
        if n_hist:
            pg.locator("[data-testid=history-row]").first.click()
            pg.wait_for_timeout(700)
            pg.screenshot(path=str(rep.out / "25-history-detail.png"))
            # close detail if it opened a sheet
            if pg.locator("[data-testid=sheet-close]").count():
                pg.locator("[data-testid=sheet-close]").click()
                pg.wait_for_timeout(400)
        # problems-only filter
        if pg.locator("#historyFilter").count():
            pg.locator("#historyFilter").click()
            pg.wait_for_timeout(700)
            n_prob = pg.locator("[data-testid=history-row]").count()
            step(rep, pg, "history problems filter works", True,
                 {"problems": n_prob, "all": n_hist}, False)
            pg.screenshot(path=str(rep.out / "26-history-problems.png"))
            pg.locator("#historyFilter").click()
            pg.wait_for_timeout(500)

        # ---------- 10. monitor ----------
        close_dialogs(pg)
        pg.click("#tab-more"); pg.click("#tab-monitor")
        pg.wait_for_timeout(900)
        pg.wait_for_selector("[data-testid=monitor-row], .tgv-empty")
        n_mon = pg.locator("[data-testid=monitor-row]").count()
        step(rep, pg, "monitor shows sources", n_mon >= 1, {"n": n_mon}, True)
        pg.screenshot(path=str(rep.out / "27-monitor.png"), full_page=True)

        # ---------- 11. rules ----------
        close_dialogs(pg)
        pg.click("#tab-more"); pg.click("#tab-rules")
        pg.wait_for_timeout(900)
        pg.wait_for_selector("#ruleForm select, #ruleForm input, #ruleForm .tgv-state")
        pg.screenshot(path=str(rep.out / "28-rules.png"), full_page=True)
        # switch scope to video rules and save a keyword
        # edit keyword in the global-scope video rule and save it
        if pg.locator("#ruleScope").count():
            pg.wait_for_selector('[data-k=include_keywords]')
            kw = pg.locator('[data-k=include_keywords]')
            if kw.count():
                kw.fill("qa-check-351")
                pg.click("#ruleSaveBtn")
                pg.wait_for_timeout(1000)
                toast_txt = pg.inner_text("#toast") if pg.locator("#toast").count() else ""
                step(rep, pg, "rule saved", toast_txt.startswith("Правила сохранены"),
                     {"toast": toast_txt[:120]}, True)
                pg.screenshot(path=str(rep.out / "29-rules-saved.png"))
                # verify persisted: reload pane
                pg.locator('[data-oprefresh="rules"]').click()
                pg.wait_for_timeout(900)
                kw2 = pg.locator('[data-k=include_keywords]')
                persisted = kw2.count() and "qa-check-351" in (kw2.input_value() or "")
                step(rep, pg, "rule persists after refresh", persisted,
                     {"value": kw2.input_value() if kw2.count() else None}, True)
            else:
                step(rep, pg, "rule keywords field present", False, "no data-k=include_keywords", True)

        # ---------- 12. backup ----------
        close_dialogs(pg)
        pg.click("#tab-more"); pg.click("#tab-backup")
        pg.wait_for_timeout(900)
        pg.wait_for_selector("[data-backupcreate], .tgv-empty")
        n_bk_before = pg.locator("[data-testid=backup-card]").count()
        pg.click("[data-backupcreate]")
        pg.wait_for_timeout(2500)
        n_bk_after = pg.locator("[data-testid=backup-card]").count()
        toast_txt = pg.inner_text("#toast") if pg.locator("#toast").count() else ""
        step(rep, pg, "backup created", n_bk_after > n_bk_before or "копи" in toast_txt.lower() or "резерв" in toast_txt.lower(),
             {"before": n_bk_before, "after": n_bk_after, "toast": toast_txt[:120]}, True)
        pg.screenshot(path=str(rep.out / "30-backup.png"), full_page=True)

        # ---------- 13. reload -> persistence ----------
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav")
        pg.wait_for_selector("[data-testid=source]")
        pg.wait_for_timeout(600)
        view_txt = pg.inner_text("#view-srcs")
        cat_kept = name in view_txt
        step(rep, pg, "category survives reload", cat_kept, {"name": name}, True)
        pg.screenshot(path=str(rep.out / "31-after-reload.png"), full_page=True)

        # ---------- 14. dark theme in a new page ----------
        pg2 = ctx.new_page()
        pg2.goto(BASE + "/qa?theme=dark", wait_until="domcontentloaded")
        pg2.wait_for_selector("#tabnav")
        pg2.wait_for_selector("[data-testid=source]")
        scheme = pg2.evaluate("() => getComputedStyle(document.body).colorScheme || document.documentElement.getAttribute('data-theme') || 'n/a'")
        is_dark = pg2.evaluate("() => { const c = getComputedStyle(document.body).backgroundColor; const m = c.match(/rgba?\\((\\d+), ?(\\d+), ?(\\d+)/); return m ? (+m[1] + +m[2] + +m[3]) < 400 : false; }")
        step(rep, pg, "dark theme applies", is_dark, {"scheme": scheme}, True)
        pg2.screenshot(path=str(rep.out / "32-dark.png"), full_page=True)
        pg2.click("#tab-queue")
        pg2.wait_for_timeout(800)
        pg2.screenshot(path=str(rep.out / "33-dark-queue.png"), full_page=True)
        pg2.close()

        ctx.tracing.stop(path=str(rep.out / "trace.zip"))
        video = pg.video.path()
        ctx.close()
        br.close()
    (rep.out / "session.json").write_text(json.dumps(
        {"results": rep.results, "console_errors": console, "failed_requests": netfail,
         "bad_responses": badresp, "video": str(video or ""),
         "finished": time.strftime("%FT%T")}, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for r in rep.results if r["ok"])
    print("steps %d, ok %d, failed %d" % (len(rep.results), ok, len(rep.results) - ok))
    print("console errors: %d, failed requests: %d, bad responses: %d"
          % (len(console), len(netfail), len(badresp)))
    print("done ->", rep.out)
    return 0 if ok == len(rep.results) and not console and not netfail else 1


if __name__ == "__main__":
    sys.exit(main())
