"""UX / E2E checks for the tg-video Mini App 3.4.0 iteration.

Runs like a user: opens the app, walks every pane, expands the category manager,
opens forms and confirmations, breaks the API on purpose and verifies that the
interface still explains itself.

    docker run --rm --network host -v $PWD:/work -w /work \
        qa340-playwright:1.65.2 python3 tests/e2e/ux_qa.py --out /out
"""
from __future__ import annotations

import argparse
import os
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.sync_api import sync_playwright

CYR = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")
BASE = os.environ.get("QA_APP_URL", "http://127.0.0.1:8092")


class Report:
    def __init__(self, out):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.rows = []
        self.console = []

    def ok(self, name, passed, detail=None):
        self.rows.append({"name": name, "ok": bool(passed), "detail": detail})
        mark = "ok  " if passed else "FAIL"
        extra = "" if passed else json.dumps(detail, ensure_ascii=False)[:220]
        print(mark, name, extra, flush=True)

    def shot(self, page, name):
        rel = name + ".png"
        page.screenshot(path=str(self.out / rel))
        return rel

    def cyr(self, text):
        return any(ch in CYR for ch in str(text))


def nav_checks(page, rep, vw):
    nav = page.locator("#tabnav")
    rep.ok("nav visible", nav.is_visible())
    box = nav.bounding_box() or {}
    rep.ok("nav pinned to bottom", box.get("y", 0) + box.get("height", 0) > 700,
           round(box.get("y", 0) + box.get("height", 0)))
    pos = page.eval_on_selector("#tabnav", "e => getComputedStyle(e).position")
    rep.ok("nav position fixed", pos == "fixed", pos)

    labels = page.eval_on_selector_all(
        "#tabnav button", "els => els.map((e) => e.textContent.trim())")
    rep.ok("nav has 6 items", len(labels) == 6, labels)

    clipped = page.eval_on_selector_all(
        "#tabnav button",
        "els => els.filter((e) => e.scrollWidth > e.clientWidth + 1)"
        " .map((e) => e.textContent.trim())")
    rep.ok("nav labels not clipped", not clipped, clipped)

    outside = page.eval_on_selector_all(
        "#tabnav button",
        "(els) => { const vw = document.documentElement.clientWidth;"
        " return els.filter((e) => { const r = e.getBoundingClientRect();"
        " return r.left < -1 || r.right > vw + 1 || r.width < 40; })"
        " .map((e) => e.textContent.trim()); }")
    rep.ok("nav items inside viewport", not outside, outside)

    sel = page.eval_on_selector_all(
        "#tabnav button[aria-selected='true']", "els => els.length")
    rep.ok("single selected tab", sel == 1, sel)


def listbar_same_line(page, rep, tag):
    """Refresh + archive buttons must stay on one line with the row counter."""
    rb = page.locator("#btnRefresh").bounding_box()
    ab = page.locator("#btnArchive").bounding_box()
    same = abs(rb["y"] - ab["y"]) <= 2
    rep.ok("listbar buttons on one line (%s)" % tag, same,
           [round(rb["y"], 1), round(ab["y"], 1)])


def list_checks(page, rep):
    rep.ok("categories collapsed by default",
           page.locator("#catsBody").is_hidden())
    # Stats labels must use proper Russian plural forms (fixture: 2 groups).
    groups = page.locator("#sGroups").text_content()
    lgroups = page.locator("#lGroups").text_content()
    expected = {"1": "группа", "2": "группы", "3": "группы", "4": "группы"}
    rep.ok("stats label matches plural form",
           expected.get(groups) in (None, lgroups),
           [groups, lgroups])
    rep.ok("chips row visible", page.locator("#catChips").is_visible())

    page.click("#btnCatsToggle")
    page.wait_for_timeout(200)
    rep.ok("categories expand on demand",
           page.locator("#catsBody").is_visible())
    rows = page.locator("#catsList .catrow")
    n = rows.count()
    rep.ok("category rows rendered", n >= 4, n)
    heights = [round(rows.nth(i).bounding_box()["height"]) for i in range(n)]
    rep.ok("category rows compact", max(heights) <= 60, heights)
    overflow = page.eval_on_selector_all(
        "#catsList .catrow", "els => els.filter((e) => e.scrollWidth > e.clientWidth + 1).length")
    rep.ok("category rows do not overflow", overflow == 0, overflow)
    rep.shot(page, "ux-categories-open")
    page.click("#btnCatsToggle")
    page.wait_for_timeout(150)

    rep.ok("filter panel collapsed", page.locator("#filtersPanel").is_hidden())
    page.click("#btnFilters")
    page.wait_for_timeout(150)
    rep.ok("filter panel opens", page.locator("#filtersPanel").is_visible())
    rep.shot(page, "ux-filters-open")

    total = page.locator("#sourcesList .src").count()
    page.select_option("#fType", "group")
    page.wait_for_timeout(200)
    groups = page.locator("#sourcesList .src").count()
    rep.ok("type filter applies", 0 < groups < total, [groups, total])
    page.click("#btnClearFilters")
    page.wait_for_timeout(200)
    rep.ok("filters reset", page.locator("#sourcesList .src").count() == total)

    chip = page.locator("#catChips .chip").nth(1)
    chip_name = chip.text_content()
    chip.click()
    page.wait_for_timeout(250)
    active = page.locator("#catChips .chip.on").count()
    narrowed = page.locator("#sourcesList .src").count()
    rep.ok("category chip filters list", active == 1 and 0 < narrowed < total,
            [chip_name, active, narrowed, total])
    page.locator("#catChips .chip").first.click()
    page.wait_for_timeout(200)
    rep.ok("chip reset restores list",
           page.locator("#sourcesList .src").count() == total)


def dialog_checks(page, rep):
    if page.locator("#catsBody").is_hidden():
        page.click("#btnCatsToggle")
        page.wait_for_timeout(200)
    page.click("#btnAddCat")
    page.wait_for_timeout(300)
    sheet = page.locator(".tgv-sheet[data-testid='cat-form']")
    rep.ok("category form opens", sheet.count() == 1 and sheet.first.is_visible())
    box = sheet.first.bounding_box() or {}
    vp = page.viewport_size
    rep.ok("sheet fits viewport",
           box.get("width", 0) <= vp["width"] and box.get("bottom", 0) <= vp["height"] + 1
           and box.get("x", 0) >= -1,
           {k: round(v) for k, v in box.items() if k in ("x", "width", "y", "height")})
    labels = page.eval_on_selector_all(
        ".tgv-sheet .tgv-field > label", "els => els.map((e) => e.textContent)")
    rep.ok("form fields labelled", len(labels) >= 3 and all(labels), labels)
    rep.shot(page, "ux-dialog-cat-form")

    page.fill(".tgv-field[data-field='name'] input", "")
    page.fill(".tgv-field[data-field='topic_id'] input", "0")
    page.click("[data-testid='form-submit']")
    page.wait_for_timeout(250)
    invalid = page.locator(".tgv-field.tgv-invalid").count()
    still_open = page.locator(".tgv-sheet[data-testid='cat-form']").is_visible()
    rep.ok("validation blocks submit", invalid >= 1 and still_open, invalid)
    errs = page.eval_on_selector_all(
        ".tgv-field.tgv-invalid .tgv-err", "els => els.map((e) => e.textContent)")
    rep.ok("validation messages readable", bool(errs) and rep.cyr(errs[0]), errs)
    rep.shot(page, "ux-dialog-cat-invalid")

    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    rep.ok("escape closes sheet", page.locator(".tgv-sheet").count() == 0)

    page.click("#catsList [data-del]")
    page.wait_for_timeout(300)
    rep.ok("confirm dialog opens", page.locator("[data-testid='confirm-yes']").is_visible())
    rep.shot(page, "ux-dialog-confirm")
    page.click("[data-testid='confirm-no']")
    page.wait_for_timeout(300)
    rep.ok("confirm can be cancelled", page.locator("[data-testid='confirm-yes']").count() == 0)


def pane_checks(page, rep):
    page.click("#tabnav button[data-tab='queue']")
    page.wait_for_selector("[data-testid='queue-row']", timeout=8000)
    q = page.inner_text("#ops-queue")
    rep.ok("queue localized", "В очереди" in q and "отправлено" in q.lower(), q[:60])
    rep.ok("queue has no undefined", "undefined" not in q and "NaN" not in q)
    rep.ok("queue stats complete", page.locator("#ops-queue .stat").count() == 9,
           page.locator("#ops-queue .stat").count())
    pills = page.eval_on_selector_all(
        "#ops-queue .pill", "els => els.map((e) => e.textContent.trim())")
    bad = [p for p in pills if p and not rep.cyr(p)]
    rep.ok("queue pills in Russian", not bad, bad)
    widths = page.eval_on_selector_all(
        "#ops-queue .qact button", "els => els.map((e) => Math.round(e.getBoundingClientRect().width))")
    rep.ok("queue actions compact", all(w <= 200 for w in widths) if widths else True, widths)
    qclip = page.eval_on_selector_all(
        "#ops-queue .statrow span:not(.pill)",
        "els => { const vw = document.documentElement.clientWidth;"
        " return els.filter((e) => e.scrollWidth > e.clientWidth + 1 ||"
        " e.getBoundingClientRect().right > vw + 1)"
        " .map((e) => e.textContent.trim()); }")
    rep.ok("queue state text fits", not qclip, qclip)
    rep.shot(page, "ux-queue")

    page.click("#tabnav button[data-tab='monitor']")
    page.wait_for_selector("[data-testid='monitor-row']", timeout=8000)
    html = page.inner_text("#ops-monitor")
    bad_words = [w for w in ("quiet", "archived", "unknown", "access_lost", "paused", "active")
                 if w in html]
    rep.ok("monitor statuses localized", not bad_words, bad_words)
    rep.ok("monitor explains metrics", "за 24 ч" in html)
    rep.shot(page, "ux-monitor")

    page.click("#tabnav button[data-tab='history']")
    page.wait_for_selector("[data-testid='history-row']", timeout=8000)
    h = page.inner_text("#ops-history")
    rep.ok("history labels localized", "Доставлено" in h or "доставлено" in h, h[:60])
    rep.shot(page, "ux-history")

    page.click("#tabnav button[data-tab='rules']")
    page.wait_for_timeout(600)
    r = page.inner_text("#ops-rules")
    rep.ok("rules localized", "Включать" in r and "Исключать" in r and "Include" not in r)
    rep.shot(page, "ux-rules")

    page.click("#tabnav button[data-tab='backup']")
    page.wait_for_timeout(600)
    b = page.inner_text("#ops-backup")
    rep.ok("backup shows size unit", any(u in b for u in (" Б", " КБ", " МБ", " ГБ")), b[:80])
    rep.ok("backup has create action",
           page.locator("[data-backupcreate]").count() == 1)
    rep.shot(page, "ux-backup")

    page.click("#tabnav button[data-tab='srcs']")
    page.wait_for_timeout(300)
    rep.ok("sources pane restored", page.locator("#sourcesList .src").count() > 0)


def error_checks(page, rep):
    page.route("**/api/state*", lambda route: route.abort())
    page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(900)
    box = page.locator("[data-testid='load-error']")
    rep.ok("failed load shows a state box", box.count() == 1 and box.is_visible())
    text = box.inner_text() if box.count() else ""
    rep.ok("failed load explained in Russian", rep.cyr(text) and "Повторить" in text, text[:80])
    rep.shot(page, "ux-load-error")

    page.unroute("**/api/state*")
    page.click("[data-testid='state-action']")
    page.wait_for_timeout(900)
    rep.ok("retry restores the list",
           page.locator("#sourcesList .src").count() > 0,
           page.locator("#sourcesList .src").count())


def narrow_checks(page390, rep):
    page390.set_viewport_size({"width": 320, "height": 568})
    page390.wait_for_timeout(400)
    sw = page390.evaluate("document.documentElement.scrollWidth")
    vw = page390.evaluate("document.documentElement.clientWidth")
    rep.ok("320px no horizontal scroll", sw <= vw + 1, [sw, vw])
    clipped = page390.eval_on_selector_all(
        "#tabnav button", "els => els.filter((e) => e.scrollWidth > e.clientWidth + 1)"
        " .map((e) => e.textContent.trim())")
    rep.ok("320px nav labels fit", not clipped, clipped)
    listbar_same_line(page390, rep, "320px")
    rep.shot(page390, "ux-320-sources")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--out", default="/out")
    args = ap.parse_args()

    rep = Report(args.out)
    with sync_playwright() as pw:
        br = pw.chromium.launch(args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844},
                            device_scale_factor=2, is_mobile=True,
                            has_touch=True, locale="ru-RU")
        page = ctx.new_page()
        page.on("console", lambda m: m.type == "error" and rep.console.append(m.text[:200]))
        page.on("pageerror", lambda e: rep.console.append("pageerror " + str(e)[:200]))
        page.goto(args.base + "/qa", wait_until="domcontentloaded")
        page.wait_for_function(
            "() => { const n = document.getElementById('rowcount');"
            " return n && n.textContent.indexOf('из') > -1; }", timeout=15000)
        page.wait_for_timeout(200)

        nav_checks(page, rep, 390)
        listbar_same_line(page, rep, "390px")
        list_checks(page, rep)
        dialog_checks(page, rep)
        pane_checks(page, rep)
        error_checks(page, rep)
        narrow_checks(page, rep)

        unexpected = [c for c in rep.console
                      if "ERR_FAILED" not in c and "net::" not in c]
        rep.ok("no unexpected console errors", not unexpected, unexpected[:5])
        ctx.close()
        br.close()

    failed = [r for r in rep.rows if not r["ok"]]
    (Path(args.out) / "ux-report.json").write_text(
        json.dumps({"checks": len(rep.rows), "failed": len(failed),
                    "failures": failed}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("checks %d failed %d" % (len(rep.rows), len(failed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
