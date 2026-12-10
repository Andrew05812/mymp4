"""Visual + E2E QA harness for the tg-video Mini App.

Renders the real frontend in headless Chromium against the fixture backend
(tests/e2e/fixture_app.py, route /qa mounts Telegram WebApp mock).
Writes screenshots and a JSON metrics report.

    docker run --rm --network host -v $PWD:/work -w /work \
        qa340-playwright:1.65.2 python3 tests/e2e/visual_qa.py --out /out
"""
from __future__ import annotations

import argparse
import os

BASE = os.environ.get("QA_APP_URL", "http://127.0.0.1:8092")
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.sync_api import sync_playwright
from telegram_mock import VIEWPORTS

TABS = ["srcs", "posts", "queue", "history", "monitor", "rules", "topics", "backup", "accounts"]

MEASURE = r"""
() => {
  const vw = document.documentElement.clientWidth;
  const out = { viewport: vw,
    scrollWidth: document.documentElement.scrollWidth,
    offenders: [], small: [], overlaps: [], wrappedAct: [] };
  const vis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  document.querySelectorAll("button,select,input,.src,.card,.stat,.pill,.badge,a")
    .forEach((el) => {
      if (!vis(el)) return;
      const r = el.getBoundingClientRect();
      let scrolls = false;
      for (let q = el.parentElement; q; q = q.parentElement) {
        const st = getComputedStyle(q);
        if ((st.overflowX === "auto" || st.overflowX === "scroll") &&
            q.scrollWidth > q.clientWidth + 1) { scrolls = true; break; }
      }
      if (!scrolls && (r.right > vw + 1 || r.left < -1)) {
        out.offenders.push({
          tag: el.tagName.toLowerCase(),
          cls: String(el.className || "").slice(0, 40),
          left: Math.round(r.left), right: Math.round(r.right),
          text: String(el.textContent || "").trim().slice(0, 24)
        });
      }
    });
  document.querySelectorAll("button,select,[data-sel]").forEach((el) => {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0 && (r.width < 30 || r.height < 34)) {
      out.small.push({
        text: String(el.textContent || el.tagName).trim().slice(0, 16),
        w: Math.round(r.width), h: Math.round(r.height)
      });
    }
  });
  document.querySelectorAll(".src .act").forEach((actBlock) => {
    const tops = new Set([...actBlock.children]
      .filter((c) => c.getBoundingClientRect().height > 0)
      .map((c) => Math.round(c.getBoundingClientRect().top)));
    if (tops.size > 1) {
      out.wrappedAct.push({rows: tops.size, kids: actBlock.children.length});
    }
  });
  document.querySelectorAll(".src").forEach((card) => {
    const a = card.querySelector(".avatar");
    const b = card.querySelector(".body");
    if (!a || !b) return;
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    if (ra.right > rb.left + 2 && ra.bottom > rb.top + 2 && rb.right > ra.left + 2) {
      out.overlaps.push(String(b.textContent || "").trim().slice(0, 20));
    }
  });
  return out;
}
"""


class Rec:
    def __init__(self, out):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.shots = []
        self.checks = []
        self.console = []

    def check(self, name, ok, detail=None):
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})

    def shot(self, page, vp, theme, step):
        rel = "%s/%s/%s.png" % (vp, theme, step)
        p = self.out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(p))
        self.shots.append(rel)
        return rel


def open_page(pw, rec, w, h, theme):
    br = pw.chromium.launch(args=["--no-sandbox"])
    ctx = br.new_context(viewport={"width": w, "height": h},
                        device_scale_factor=2,
                        is_mobile=w < 700, has_touch=w < 700,
                        color_scheme=theme, locale="ru-RU", reduced_motion="no-preference")
    # The host has no outbound internet: never let external assets block a render.
    ctx.route("**/*", lambda route: route.abort()
             if "127.0.0.1" not in route.request.url else route.continue_())
    page = ctx.new_page()
    page.on("console", lambda m: m.type == "error" and rec.console.append(m.text[:300]))
    page.on("pageerror", lambda e: rec.console.append("pageerror " + str(e)[:300]))
    return br, ctx, page


def settle(page):
    page.wait_for_function(
        "() => { const r = document.getElementById('rowcount');"
        " return r && r.textContent.indexOf('\u0438\u0437') > -1; }",
        timeout=10000)
    page.wait_for_timeout(120)


def sweep(pw, rec, base, vp, w, h, theme):
    br, ctx, page = open_page(pw, rec, w, h, theme)
    shots = []
    try:
        page.goto(base + "/qa?theme=" + theme, wait_until="domcontentloaded")
        settle(page)
        shots.append(rec.shot(page, vp, theme, "sources"))
        m = page.evaluate(MEASURE)
        rec.check("%s/%s narrow" % (vp, theme), m["scrollWidth"] <= m["viewport"] + 1,
                  {"scrollWidth": m["scrollWidth"], "viewport": m["viewport"]})
        rec.check("%s/%s fits" % (vp, theme), not m["offenders"], m["offenders"][:5])
        rec.check("%s/%s no-overlap" % (vp, theme), not m["overlaps"], m["overlaps"][:5])
        rec.check("%s/%s touch" % (vp, theme), not m["small"], m["small"][:6])
        # Select + two actions must stay on one line, otherwise the card grows a
        # stray half-row and the second button drifts out of reach of the thumb.
        rec.check("%s/%s card-actions one line" % (vp, theme),
                  not m.get("wrappedAct"), m.get("wrappedAct", [])[:3])
        for tab in TABS[1:]:
            page.click("#tabnav button[data-tab='%s']" % tab)
            page.wait_for_timeout(400)
            shots.append(rec.shot(page, vp, theme, "tab-" + tab))
            mt = page.evaluate(MEASURE)
            rec.check("%s/%s/%s narrow" % (vp, theme, tab),
                      mt["scrollWidth"] <= mt["viewport"] + 1,
                      {"scrollWidth": mt["scrollWidth"], "viewport": mt["viewport"]})
            rec.check("%s/%s/%s fits" % (vp, theme, tab), not mt["offenders"],
                      mt["offenders"][:5])
    finally:
        ctx.close()
        br.close()
    return shots


def flows(pw, rec, base):
    br, ctx, page = open_page(pw, rec, 390, 844, "light")
    state = lambda: page.evaluate(
        "async () => (await (await fetch('/api/state', {headers:"
        " {'X-Init-Data': Telegram.WebApp.initData}})).json())")
    try:
        page.goto(base + "/qa", wait_until="domcontentloaded")
        settle(page)
        n0 = page.locator("#sourcesList .src").count()
        rec.check("list rendered", n0 >= 8, n0)
        rec.shot(page, "390x844-flow", "light", "01-sources")

        page.fill("#q", "\u041a\u0438\u043d\u043e")
        page.wait_for_timeout(200)
        n1 = page.locator("#sourcesList .src").count()
        rec.check("search narrows", 0 < n1 < n0, [n1, n0])
        rec.shot(page, "390x844-flow", "light", "02-search")

        page.click("#btnFilters")
        page.wait_for_timeout(150)
        page.click("#btnClearFilters")
        page.wait_for_timeout(250)
        rec.check("search reset", page.locator("#sourcesList .src").count() == n0)
        rec.check("filters panel opens",
                  page.locator("#filtersPanel").is_visible())

        page.select_option("#fType", "group")
        page.wait_for_timeout(200)
        rows = page.locator("#sourcesList .src")
        rec.check("type filter groups", rows.count() > 0 and rows.count() < n0,
                  rows.count())
        rec.shot(page, "390x844-flow", "light", "03-filter-groups")
        page.click("#btnClearFilters")
        page.wait_for_timeout(150)
    finally:
        ctx.close()
        br.close()


def flows_assign(pw, rec, base):
    br, ctx, page = open_page(pw, rec, 390, 844, "light")
    try:
        page.goto(base + "/qa", wait_until="domcontentloaded")
        settle(page)
        sel = page.locator("#sourcesList select").first
        before = sel.input_value()
        opts = sel.locator("option").all()
        values = [o.get_attribute("value") for o in opts]
        values = [v for v in values if v]
        target = values[0] if str(before) != values[0] else values[1]
        sel.select_option(target)
        page.wait_for_timeout(900)
        after = page.locator("#sourcesList select").first.input_value()
        rec.check("assign persists", str(after) == str(target), [before, target, after])

        page.locator("[data-sel]").first.click()
        page.wait_for_timeout(250)
        shown = page.locator("#bulkbar").evaluate("el => getComputedStyle(el).display")
        rec.check("bulkbar opens", shown != "none", shown)
        rec.shot(page, "390x844-flow", "light", "04-bulkbar")
        page.click("#btnClearSel")
        page.wait_for_timeout(250)
        hidden = page.locator("#bulkbar").evaluate("el => getComputedStyle(el).display")
        rec.check("bulkbar closes", hidden == "none", hidden)

        page.click("#btnArchive")
        page.wait_for_timeout(350)
        rec.shot(page, "390x844-flow", "light", "05-archive")
        rec.check("archive pill visible",
                  page.locator("#modePill").is_visible())
        page.click("#btnArchive")
        page.wait_for_timeout(250)
    finally:
        ctx.close()
        br.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--out", default="/out")
    ap.add_argument("--viewports", default="all")
    ap.add_argument("--skip-flows", action="store_true")
    args = ap.parse_args()

    rec = Rec(args.out)
    vps = VIEWPORTS if args.viewports == "all" else [
        v for v in VIEWPORTS if v[0] in args.viewports.split(",")]
    t0 = time.time()
    with sync_playwright() as pw:
        for vp, w, h in vps:
            for theme in ("light", "dark"):
                sweep(pw, rec, args.base, vp, w, h, theme)
                print("swept", vp, theme, "%.1fs" % (time.time() - t0), flush=True)
        if not args.skip_flows:
            flows(pw, rec, args.base)
            print("flows done", flush=True)
            flows_assign(pw, rec, args.base)

    failed = [c for c in rec.checks if not c["ok"]]
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base": args.base,
        "mode": "headless Chromium, emulated Telegram WebApp bridge from /qa",
        "checks": len(rec.checks),
        "failed": len(failed),
        "failures": failed,
        "console": rec.console,
        "shots": rec.shots,
    }
    (Path(args.out) / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("checks %d failed %d shots %d" % (len(rec.checks), len(failed), len(rec.shots)))
    for f in failed[:20]:
        print("FAIL", f["name"], str(f["detail"])[:180])
    for c in rec.console[:10]:
        print("CONSOLE", c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
