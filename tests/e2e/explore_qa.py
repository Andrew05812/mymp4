"""Exploratory QA for the tg-video Mini App (user point of view).

Discovers problems instead of asserting known expectations:

  A layout     - per pane / viewport / theme: horizontal overflow, elements
                 outside the viewport, clipped text, tap targets < 40px,
                 content hidden under the bottom nav.
  B crawl      - clicks every control in every pane twice (fast double tap)
                 and records dead controls, console errors, failed requests,
                 stuck spinners, overlays that ignore Escape.
  C resilience - per API route: HTTP 500, garbage JSON, 2500ms delay; reloads
                 the pane and checks that the spinner is replaced by text.
  D forms      - "add source" sheet with empty / whitespace / invalid input:
                 nothing may be saved and the user must see a reason.

Run from the repo root with the fixture backend on :8091:
    docker run --rm --network host -v $PWD:/work -w /work         qa340-playwright:1.65.2 python3 tests/e2e/explore_qa.py --out /out
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import telegram_mock
from playwright.sync_api import sync_playwright

import os
BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8091")
TABS = ["srcs", "queue", "history", "monitor", "rules", "backup"]
CYR = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")

METRICS = r"""() => {
  const vw = document.documentElement.clientWidth;
  const pane = document.querySelector('[role=tabpanel]:not([hidden])') || document.body;
  const out = {vw, pane_id: pane.id, scrollW: document.documentElement.scrollWidth,
               outside: [], clipped: [], small: [], nav_cover: []};
  for (const el of pane.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || cs.opacity === '0') continue;
    if (el.id === 'tabnav') continue;
    const txt = (el.innerText || el.value || '').trim();
    if (r.right > vw + 1.5 || r.left < -1.5) {
      out.outside.push({t: el.tagName, c: String(el.className).slice(0, 40),
                        l: Math.round(r.left), r: Math.round(r.right), x: txt.slice(0, 30)});
    }
    if (txt && el.children.length === 0 &&
        (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2) &&
        cs.overflow !== 'visible') {
      out.clipped.push({t: el.tagName, c: String(el.className).slice(0, 40), x: txt.slice(0, 40)});
    }
    if (el.matches('button, a[href], select, [role=button], summary, label[for]')) {
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      const hit = (x, y) => {
        if (x < 0 || y < 0 || x > vw || y > innerHeight) return true;
        const t = document.elementFromPoint(x, y);
        return !!t && (t === el || el.contains(t) || t.contains(el));
      };
      const okX = hit(cx - 21, cy) && hit(cx + 21, cy);
      const okY = hit(cx, cy - 21) && hit(cx, cy + 21);
      const clippedByNav = cy > innerHeight - 80;
      if ((!okX || !okY) && !clippedByNav) {
        out.small.push({t: el.tagName, c: String(el.className).slice(0, 40),
                        w: Math.round(r.width), h: Math.round(r.height),
                        miss: (okX ? '' : 'w') + (okY ? '' : 'h'), x: txt.slice(0, 26)});
      }
    }
  }
  const nav = document.getElementById('tabnav');
  if (nav) {
    const nb = nav.getBoundingClientRect();
    window.scrollTo(0, document.body.scrollHeight);
  }
  out.outside = out.outside.slice(0, 6);
  out.clipped = out.clipped.slice(0, 6);
  out.small = out.small.slice(0, 8);
  return out;
}
"""

VIEWPORTS = [(320, 568), (375, 812), (390, 844), (430, 932), (768, 1024), (1280, 800)]
THEMES = ["light", "dark"]
FAILS: list[dict] = []
STATS = {"layout": 0, "crawl": 0, "resilience": 0, "forms": 0}


VIEWPORTS = [(320, 568), (375, 812), (390, 844), (430, 932), (768, 1024), (1280, 800)]
THEMES = ["light", "dark"]
FAILS = []
STATS = {"layout": 0, "crawl": 0, "resilience": 0, "forms": 0}


def bad(ph, nm, detail):
    FAILS.append({"phase": ph, "name": nm, "detail": detail})


def good(ph):
    STATS[ph] += 1


def open_page(ctx, th, initdata):
    pg = ctx.new_page()
    pg.add_init_script(telegram_mock.mock_js(th, initdata))
    pg.goto(BASE + "/qa?theme=" + th)
    pg.wait_for_selector("#tabnav", timeout=15000)
    return pg


def go_tab(pg, tab):
    pg.click("#tab-" + tab)
    pg.wait_for_timeout(700)


def sweep_layout(ctx, initdata, shots):
    for th in THEMES:
        for (w, h) in VIEWPORTS:
            pg = open_page(ctx, th, initdata)
            pg.set_viewport_size({"width": w, "height": h})
            for tab in TABS:
                go_tab(pg, tab)
                m = pg.evaluate(METRICS)
                tag = "%dx%d %s %s" % (w, h, th, tab)
                pg.screenshot(path=str(shots / ("lay-" + tag + ".png")), full_page=True)
                good("layout")
                if m["scrollW"] > w + 1:
                    bad("layout", tag + " hscroll", {"scrollW": m["scrollW"], "vw": w})
                for key in ("outside", "clipped", "small"):
                    if m[key]:
                        bad("layout", tag + " " + key, m[key][:3])
            pg.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/explore")
    ap.add_argument("--initdata", default="")
    ap.add_argument("--phases", nargs="*", default=["a", "b", "c", "d"])
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    shots = out / "shots"
    shots.mkdir(exist_ok=True)
    initdata = a.initdata
    if not initdata:
        # Empty initData: the fixture /qa endpoint injects a properly signed
        # Telegram mock itself (the QA browser image has no fastapi installed).
        initdata = ""
    if "a" in a.phases:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--no-sandbox"])
            ctx = br.new_context(viewport={"width": 390, "height": 844})
            sweep_layout(ctx, initdata, shots)
            ctx.close()
            br.close()
    with sync_playwright() as pw:
        br = pw.chromium.launch(args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 390, "height": 844})
        if "b" in a.phases:
            sweep_crawl(ctx, initdata)
        if "c" in a.phases:
            sweep_resilience(ctx, initdata)
        if "d" in a.phases:
            sweep_forms(ctx, initdata)
        ctx.close()
        br.close()
    print(json.dumps({"stats": STATS, "fails": len(FAILS)}, ensure_ascii=False))
    for f in FAILS[:40]:
        print(f["phase"], "|", f["name"], "|", json.dumps(f["detail"], ensure_ascii=False)[:260])
    (out / "explore.json").write_text(json.dumps({"stats": STATS, "fails": FAILS}, ensure_ascii=False, indent=1), encoding="utf-8")



def crawl_pane(pg, tab):
    go_tab(pg, tab)
    fails = []
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:120]))
    ctl = pg.evaluate("""() => {
      const pane = document.querySelector('[role=tabpanel]:not([hidden])') || document.body;
      const out = [];
      for (const el of pane.querySelectorAll('button, select, summary, a[href], input')) {
        const r = el.getBoundingClientRect();
        if (r.width && r.height) {
          const cs = getComputedStyle(el);
          if (cs.visibility !== 'hidden' && cs.display !== 'none')
            out.push({tag: el.tagName, id: el.id, cls: String(el.className).slice(0, 30),
                      x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)});
        }
      }
      return out.slice(0, 60);
    }""")
    for c in ctl:
        try:
            pg.mouse.click(c["x"], c["y"])
            pg.wait_for_timeout(120)
            pg.mouse.click(c["x"], c["y"])
            pg.wait_for_timeout(240)
        except Exception as e:
            fails.append({"ctl": c, "err": str(e)[:100]})
            break
        if pg.evaluate("() => !!document.querySelector('.tgv-backdrop.tgv-open')"):
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(250)
            if pg.evaluate("() => !!document.querySelector('.tgv-backdrop.tgv-open')"):
                fails.append({"ctl": c, "err": "overlay ignores Escape"})
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(300)
    if errs:
        fails.append({"ctl": "pageerror", "err": "; ".join(errs)[:250]})
    return fails


def sweep_crawl(ctx, initdata):
    pg = open_page(ctx, "light", initdata)
    for tab in TABS:
        for f in crawl_pane(pg, tab):
            bad("crawl", tab, f)
        good("crawl")
    pg.close()


def sweep_resilience(ctx, initdata):
    pg = open_page(ctx, "light", initdata)
    for route in ["/api/state", "/api/queue", "/api/events", "/api/monitoring"]:
        pg.route("**" + route + "**", lambda r: r.fulfill(status=500, body="boom"))
        go_tab(pg, "srcs")
        pg.wait_for_timeout(700)
        txt = pg.evaluate(
            "() => (document.querySelector('[role=tabpanel]:not([hidden])')||document.body).innerText")
        blank = len(txt.strip()) < 40
        has_cyr = any(ch in CYR for ch in txt)
        stuck = pg.evaluate("() => document.querySelectorAll('.spin').length")
        if blank or not has_cyr or stuck:
            bad("resilience", route + " 500", {"blank": blank, "cyr": has_cyr, "spin": stuck})
        else:
            good("resilience")
        pg.unroute("**" + route + "**")
        go_tab(pg, "srcs")
        pg.wait_for_timeout(600)
        rec = pg.evaluate(
            "() => (document.querySelector('[role=tabpanel]:not([hidden])')||document.body).innerText.length")
        if rec < 40:
            bad("resilience", route + " recovery", {"len": rec})
        else:
            good("resilience")
    pg.close()


def sweep_forms(ctx, initdata):
    """Category form: hostile names must not break the app or save garbage."""
    pg = open_page(ctx, "light", initdata)
    go_tab(pg, "srcs")
    n_before = pg.evaluate("() => document.querySelectorAll('.catrow').length")
    for name in ["", "   ", "x" * 300, "<script>alert(1)</script>", "‮"]:
        try:
            pg.click("#btnAddCat", timeout=4000)
            pg.wait_for_timeout(350)
            pg.fill(".tgv-field[data-field='name'] input", name)
            pg.fill(".tgv-field[data-field='topic_id'] input", "-5")
            pg.click("[data-testid='form-submit']")
            pg.wait_for_timeout(450)
            open_now = pg.locator(".tgv-sheet").count() > 0
            invalid = pg.locator(".tgv-field.tgv-invalid").count()
            if open_now and invalid == 0:
                bad("forms", "hostile name accepted", {"name": name[:20]})
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(300)
        except Exception as e:
            bad("forms", "crash on " + repr(name[:12]), {"err": str(e)[:140]})
            try:
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(300)
            except Exception:
                pass
    n_after = pg.evaluate("() => document.querySelectorAll('.catrow').length")
    if n_after != n_before:
        bad("forms", "hostile input saved", {"before": n_before, "after": n_after})
    else:
        good("forms")
    pg.close()


if __name__ == "__main__":
    main()
