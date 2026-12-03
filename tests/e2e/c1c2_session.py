"""Session C1/C2 (3.5.2): quick-add source + per-source pause/resume.

C1 add-source: inline validation, unknown ref, already-listed,
resolvable-but-not-in-dialogs (honest toast), channel from the account
dialogs picked up by refresh.
C2 pause/resume: pause form with duration, badge, resume, indefinite.
Writes screenshots and session.json to QA_OUT.
"""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8092")
OUT = Path(os.environ.get("QA_OUT", "/artifacts/c1c2"))
C1, C2, cons, bad = [], [], [], []


def c1(name, ok, detail=""):
    C1.append((name, bool(ok)))
    print(("ok  " if ok else "FAIL"), name,
          "" if ok else json.dumps(detail, ensure_ascii=False)[:200], flush=True)


def c2(name, ok, detail=""):
    C2.append((name, bool(ok)))
    print(("ok  " if ok else "FAIL"), name,
          "" if ok else json.dumps(detail, ensure_ascii=False)[:200], flush=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=False, args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.on("console", lambda m: cons.append(m.text) if m.type == "error" else None)
        pg.on("response", lambda r: bad.append(
            "%d %s" % (r.status, r.url)) if r.status >= 400 else None)
        pg.set_default_timeout(15000)
        pg.goto(BASE + "/qa", wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav")
        pg.wait_for_selector("[data-testid=source]")
        pg.wait_for_timeout(600)
        pg.screenshot(path=str(OUT / "01-sources.png"))
        c1("C1 add-source button in listbar", pg.locator("#btnAddSrc").count() == 1)
        c1("C1 pause button on active source card",
           pg.locator('[data-pause="1001"]').count() == 1)
        c2("C2 seeded paused sources show badge",
           pg.locator(".badge.pause").count() >= 2)

        def open_add():
            pg.click("#btnAddSrc")
            pg.wait_for_selector("[data-testid=addsrc-form]")

        # empty ref -> inline validation error, modal stays open
        open_add()
        pg.locator("[data-field=ref] input").fill(" ")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_timeout(400)
        err = pg.locator("[data-field=ref] .tgv-err").inner_text()
        c1("C1 empty ref blocked with inline error", "Введите" in err, err)
        c1("C1 modal stays open on validation error",
           pg.locator("[data-testid=addsrc-form]").count() == 1)
        pg.screenshot(path=str(OUT / "02-c1-empty-ref.png"))
        pg.click("[data-testid=form-cancel]")
        pg.wait_for_timeout(300)

        # unknown ref -> backend resolve error toast, modal closes
        open_add()
        pg.locator("[data-field=ref] input").fill("no_such_channel_xyz_352")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=addsrc-form]", state="detached")
        toast = pg.locator("#toast").inner_text()
        c1("C1 unknown ref shows resolve error",
           "cannot resolve" in toast or "наш" in toast, toast)
        pg.wait_for_timeout(400)

        # already-listed channel -> info toast, still exactly one card
        open_add()
        pg.locator("[data-field=ref] input").fill("technoreview")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=addsrc-form]", state="detached")
        toast = pg.locator("#toast").inner_text()
        n1001 = pg.locator("[data-testid=source]", has_text="ТехноОбзор").count()
        c1("C1 already-listed channel: toast + single card",
           "уже в списке" in toast and n1001 == 1, toast)
        pg.wait_for_timeout(400)

        # resolvable but NOT in dialogs -> honest error, list unchanged
        open_add()
        pg.locator("[data-field=ref] input").fill("newqa_channel")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=addsrc-form]", state="detached")
        toast = pg.locator("#toast").inner_text()
        ids = pg.evaluate("S.sources.map(x => x.id)")
        c1("C1 not-in-dialogs channel not added to list", 2001 not in ids, ids)
        c1("C1 not-in-dialogs shows honest error toast", "диалогах" in toast, toast)
        pg.wait_for_timeout(400)
        pg.screenshot(path=str(OUT / "03-c1-not-in-dialogs.png"))

        # channel in dialogs but not in DB -> refresh picks it up
        open_add()
        pg.locator("[data-field=ref] input").fill("qa_newin_dialogs")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=addsrc-form]", state="detached")
        toast = pg.locator("#toast").inner_text()
        card = pg.locator("[data-testid=source]", has_text="QA Новый эфир")
        try:
            card.wait_for(timeout=15000)
            card = pg.locator("[data-testid=source]", has_text="QA Новый эфир")
            c1("C1 new dialog channel added to list", card.count() == 1, toast)
            c1("C1 success toast says added to list", "добавлен в список" in toast, toast)
            c1("C1 new source starts unassigned", "не назначено" in card.first.inner_text())
        except PWTimeoutError:
            c1("C1 new dialog channel added to list", False, toast)
            c1("C1 success toast says added to list", False, toast)
            c1("C1 new source starts unassigned", False)
        pg.screenshot(path=str(OUT / "04-c1-added.png"))

        # ---------- C2: pause / resume (source 1001) ----------
        pg.click('[data-pause="1001"]')
        pg.wait_for_selector("[data-testid=pause-form]")
        sel = pg.locator("[data-field=duration] select")
        c2("C2 pause form opens, default 24h", sel.input_value() == "24h")
        sel.select_option("6h")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=pause-form]", state="detached")
        pg.wait_for_timeout(500)
        pl = pg.evaluate("api('/api/pauses')")
        row = [x for x in pl["paused"] if x["source_id"] == 1001]
        c2("C2 pause stored with 6h deadline",
           bool(row) and row[0]["resume_at"] is not None, row)
        try:
            pg.locator('[data-paused="1001"]').wait_for(
                state="visible", timeout=6000)
        except PWTimeoutError:
            pass
        badge = pg.locator('[data-paused="1001"]')
        c2("C2 pause badge on card with deadline",
           badge.count() == 1 and "до" in badge.inner_text(),
           badge.inner_text() if badge.count() else "no badge")
        c2("C2 resume button replaces pause button",
           pg.locator('[data-resume="1001"]').count() == 1
           and pg.locator('[data-pause="1001"]').count() == 0)
        pg.screenshot(path=str(OUT / "05-c2-paused.png"))

        # let the pause toast fade so the resume toast is unambiguous
        pg.locator("#toast.show").wait_for(state="hidden", timeout=6000)
        pg.click('[data-resume="1001"]')
        pg.locator("#toast.show").wait_for(state="visible", timeout=6000)
        toast = pg.locator("#toast").inner_text()
        pl = pg.evaluate("api('/api/pauses')")
        c2("C2 resume removes pause",
           "возобновлён" in toast and all(x["source_id"] != 1001 for x in pl["paused"]),
           toast)
        pg.locator('[data-pause="1001"]').wait_for(state="visible", timeout=6000)
        c2("C2 pause button back after resume",
           pg.locator('[data-pause="1001"]').count() == 1)

        # indefinite pause
        pg.click('[data-pause="1001"]')
        pg.wait_for_selector("[data-testid=pause-form]")
        pg.locator("[data-field=duration] select").select_option("indefinite")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=pause-form]", state="detached")
        pg.wait_for_timeout(500)
        pl = pg.evaluate("api('/api/pauses')")
        row = [x for x in pl["paused"] if x["source_id"] == 1001]
        try:
            pg.locator('[data-paused="1001"]').wait_for(
                state="visible", timeout=6000)
        except PWTimeoutError:
            pass
        badge = pg.locator('[data-paused="1001"]')
        c2("C2 indefinite pause stored without deadline",
           bool(row) and row[0]["resume_at"] is None, row)
        c2("C2 indefinite badge shows infinity",
           badge.count() == 1 and "∞" in badge.inner_text(),
           badge.inner_text() if badge.count() else "no badge")
        pg.screenshot(path=str(OUT / "06-c2-indefinite.png"))

        # cleanup
        pg.click('[data-resume="1001"]')
        pg.wait_for_timeout(600)
        pl = pg.evaluate("api('/api/pauses')")
        c2("C2 cleanup: 1001 unpaused",
           all(x["source_id"] != 1001 for x in pl["paused"]))

        # ---------- summary ----------
        res = {
            "c1": {"total": len(C1), "ok": sum(1 for _, v in C1 if v), "steps": C1},
            "c2": {"total": len(C2), "ok": sum(1 for _, v in C2 if v), "steps": C2},
            "console_errors": cons,
            "bad_responses": bad,
        }
        json.dump(res, open(str(OUT / "session.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print("C1: %d/%d  C2: %d/%d" % (res["c1"]["ok"], res["c1"]["total"],
                                         res["c2"]["ok"], res["c2"]["total"]))
        for k, v in C1:
            if not v:
                print("  FAIL C1:", k)
        for k, v in C2:
            if not v:
                print("  FAIL C2:", k)
        print("console_errors: %d  bad_responses: %d" % (len(cons), len(bad)))
        br.close()
    failed = (res["c1"]["ok"] != res["c1"]["total"]
              or res["c2"]["ok"] != res["c2"]["total"] or cons or bad)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
