"""Session C3-C6 (3.5.2): backup restore plan, export/import, queue
settings, read-only audit log in the Mini App.

Writes screenshots and session.json to QA_OUT.
"""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8092")
OUT = Path(os.environ.get("QA_OUT", "/artifacts/c3c4"))
STEPS, cons, bad = [], [], []


def toast_clear(pg):
    try:
        pg.locator("#toast.show").wait_for(state="hidden", timeout=6000)
    except PWTimeoutError:
        pass


def step(name, ok, detail=""):
    STEPS.append((name, bool(ok)))
    print(("ok  " if ok else "FAIL"), name,
          "" if ok else json.dumps(detail, ensure_ascii=False)[:200], flush=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=False, args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844},
                             accept_downloads=True)
        pg = ctx.new_page()
        pg.on("console", lambda m: cons.append(m.text) if m.type == "error" else None)
        pg.on("response", lambda r: bad.append(
            "%d %s" % (r.status, r.url)) if r.status >= 400 else None)
        pg.set_default_timeout(15000)
        pg.goto(BASE + "/qa", wait_until="domcontentloaded")
        pg.wait_for_selector("#tabnav")
        pg.wait_for_selector("[data-testid=source]")
        pg.click("#tab-more"); pg.click("#tab-backup")
        pg.wait_for_selector("[data-backupcreate]")
        pg.wait_for_timeout(600)
        pg.screenshot(path=str(OUT / "01-backup-pane.png"))

        # ---------- C3: backup list + restore plan ----------
        cards = pg.locator("[data-testid=backup-card]")
        step("C3 backup list shows seeded copies", cards.count() == 2,
             cards.count())
        step("C3 newest copy marked",
             pg.locator("[data-testid=backup-card] .pill.ok").count() == 1)
        names = [cards.nth(i).get_attribute("data-bkname") for i in range(cards.count())]
        step("C3 valid copy is first", names and names[0].startswith("data-20261201"), names)

        # create a copy (fixture-local backup script)
        pg.click("[data-backupcreate]")
        pg.locator("#toast.show").wait_for(state="visible", timeout=10000)
        pg.wait_for_selector("[data-testid=backup-card]")
        pg.wait_for_timeout(800)
        cards = pg.locator("[data-testid=backup-card]")
        step("C3 create adds a card", cards.count() == 3, cards.count())

        # restore plan for the newest (valid) copy
        first = pg.locator("[data-testid=backup-card]").first
        first.locator("[data-restore]").click()
        pg.wait_for_selector("[data-testid=confirm]")
        pg.screenshot(path=str(OUT / "02-restore-confirm.png"))
        pg.click("[data-testid=confirm-yes]")
        pg.wait_for_selector("[data-testid=restore-plan]", timeout=15000)
        plan = pg.inner_text("[data-testid=restore-plan]")
        step("C3 plan shows safety backup", "Страховая копия" in plan, plan[:200])
        step("C3 plan shows operator steps", "systemctl stop" in plan, plan[:200])
        step("C3 plan shows rollback", "Откат" in plan, plan[:200])
        pg.screenshot(path=str(OUT / "03-restore-plan.png"))
        pg.click("[data-closereverse]")
        pg.wait_for_timeout(400)
        step("C3 plan can be closed",
             pg.locator("[data-testid=restore-plan]").count() == 0)

        # restore plan for the corrupted copy -> honest error
        toast_clear(pg)
        corrupt = pg.locator('[data-testid=backup-card][data-bkname*="20261125"]')
        corrupt.locator("[data-restore]").click()
        pg.wait_for_selector("[data-testid=confirm]")
        pg.click("[data-testid=confirm-yes]")
        pg.locator("#toast.show").wait_for(state="visible", timeout=10000)
        toast = pg.locator("#toast").inner_text()
        step("C3 corrupted copy rejected with error",
             "Восстановление невозможно" in toast, toast)
        step("C3 no plan card after failed restore",
             pg.locator("[data-testid=restore-plan]").count() == 0)
        pg.wait_for_timeout(1500)

        # ---------- C4: export / import ----------
        exp = pg.evaluate("api('/api/export')")
        step("C4 export JSON shape",
             exp.get("version") == 1 and len(exp.get("categories", [])) >= 4,
             list(exp.keys()) if isinstance(exp, dict) else type(exp))
        toast_clear(pg)
        pg.click('[data-export="json"]')
        pg.locator("#toast.show").wait_for(state="visible", timeout=10000)
        toast = pg.locator("#toast").inner_text()
        step("C4 JSON export toast", "Экспорт" in toast, toast)
        pg.wait_for_timeout(1500)
        toast_clear(pg)
        pg.click('[data-export="csv"]')
        pg.locator("#toast.show").wait_for(state="visible", timeout=10000)
        toast = pg.locator("#toast").inner_text()
        step("C4 CSV export toast", "sources.csv" in toast, toast)
        pg.wait_for_timeout(1500)

        # import: current export + one new category
        payload = json.loads(json.dumps(exp))
        payload["categories"].append(
            {"id": 990, "name": "Импорт 3.5.2", "topic_id": 999, "min_seconds": 5})
        upath = str(OUT / "import-352.json")
        with open(upath, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        toast_clear(pg)
        pg.set_input_files("#importFile", upath)
        pg.wait_for_selector("[data-testid=confirm]", timeout=10000)
        pg.click("[data-testid=confirm-yes]")
        pg.locator("#toast.show").wait_for(state="visible", timeout=15000)
        toast = pg.locator("#toast").inner_text()
        step("C4 import toast shows +1 added", "+1" in toast, toast)
        st = pg.evaluate("api('/api/state')")
        cats = [c["name"] for c in st.get("categories", [])]
        step("C4 imported category visible in state",
             "Импорт 3.5.2" in cats, cats)
        pg.screenshot(path=str(OUT / "04-imported.png"))

        # ---------- C5: queue settings ----------
        toast_clear(pg)
        pg.click("[data-opensettings]")
        pg.wait_for_selector("[data-testid=settings-form]")
        pg.locator("[data-field=queue_max_parallel] input").fill("3")
        pg.locator("[data-field=ai_enabled] select").select_option("0")
        pg.click("[data-testid=form-submit]")
        pg.wait_for_selector("[data-testid=settings-form]", state="detached")
        pg.locator("#toast.show").wait_for(state="visible", timeout=10000)
        toast = pg.locator("#toast").inner_text()
        step("C5 settings saved toast", "сохранены" in toast, toast)
        s = pg.evaluate("api('/api/settings')")["settings"]
        step("C5 settings persisted",
             s.get("queue_max_parallel") == "3" and s.get("ai_enabled") == "0", s)
        pg.wait_for_timeout(1500)

        # ---------- C6: audit log ----------
        pg.wait_for_selector("#auditList .mstats", timeout=10000)
        audit = pg.inner_text("#auditList")
        step("C6 audit lists recent operations",
             len(audit.splitlines()) >= 3, audit[:200])
        step("C6 audit shows backup operations",
             "backup" in audit, audit[:200])
        step("C6 audit shows import operation",
             "import" in audit, audit[:200])
        pg.screenshot(path=str(OUT / "05-audit.png"), full_page=True)

        # ---------- summary ----------
        res = {
            "steps": STEPS,
            "total": len(STEPS),
            "ok": sum(1 for _, v in STEPS if v),
            "console_errors": cons,
            "bad_responses": bad,
        }
        json.dump(res, open(str(OUT / "session.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print("C3-C6: %d/%d" % (res["ok"], res["total"]))
        for k, v in STEPS:
            if not v:
                print("  FAIL:", k)
        print("console_errors: %d  bad_responses: %d" % (len(cons), len(bad)))
        br.close()
    failed = res["ok"] != res["total"] or cons or bad
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
