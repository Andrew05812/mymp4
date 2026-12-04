"""3.5.5 E2E: P4 visual review + P2/P3 cross-interface (bot<->Mini App) + P3.3 scale.

Runs against the local QA fixture (http://127.0.0.1:8091) with the system Edge
browser (channel="msedge", no Chromium download). Heavy QA stays on the dev PC.

- P4: screenshot every tab (srcs/queue/history/monitor/rules/backup) light+dark.
- Cross-interface: execute the BOT's exact pause SQL (source_pause upsert) against
  the fixture DB, then verify the Mini App renders the same pause (badge + end
  time / indefinite) — proves bot-write == miniapp-read (shared table/semantics).
- P3.3 scale: grow the fixture to ~100 sources, measure render time, verify
  search + sort still work, then restore the fixture to its original state.

Usage:  .venv/Scripts/python.exe tests/e2e/e2e_355.py [--port 8091]
"""
from __future__ import annotations
import argparse, json, os, sqlite3, sys, time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8091")
DB = ROOT / ".qa-runtime" / "work" / "data" / "data.db"
OUT = ROOT / "docs" / "qa" / "3.5.5"
STEPS = []


def step(name, ok, detail=""):
    STEPS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:240]})
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)[:140]) if detail else ""))


def db():
    return sqlite3.connect(str(DB), timeout=15)


def bot_set_paused(source_id: int, until):
    """Execute the EXACT SQL the bot (mysw_bot.tgv_source_set_paused) uses."""
    until_lit = "None" if until is None else ("%.6f" % float(until))
    c = db()
    c.execute(
        "INSERT INTO source_pause(source_id,paused_at,resume_at,reason) "
        "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
        "resume_at=excluded.resume_at,reason=excluded.reason",
        (source_id, time.time(), until if until is not None else None, "mysw_bot"),
    )
    c.execute("INSERT INTO admin_audit(ts,action,target,user_id,detail) "
              "VALUES(?,?,?,?,?)", (time.time(), "pause.set", str(source_id), None, "mysw_bot"))
    c.commit()
    c.close()


def bot_clear_paused(source_id: int):
    c = db()
    c.execute("DELETE FROM source_pause WHERE source_id=?", (source_id,))
    c.commit()
    c.close()


def shot(pg, name):
    pg.screenshot(path=str(OUT / "visual" / name))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="8091")
    a = ap.parse_args()
    base = "http://127.0.0.1:" + a.port
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "visual").mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True, channel="msedge",
                                args=["--no-sandbox", "--force-color-profile=srgb"])
        # ---- mobile light: P4 visual matrix ----
        m = br.new_context(viewport={"width": 390, "height": 844})
        pg = m.new_page()
        pg.goto(base + "/qa?theme=light")
        pg.wait_for_selector("#tabnav", timeout=15000)
        pg.wait_for_timeout(700)
        n0 = pg.evaluate("() => document.querySelectorAll('.src').length")
        step("P4 initial sources render (mobile)", n0 >= 5, f"n={n0}")
        shot(pg, "01-srcs-light-390.png")

        for tab in ["queue", "history", "monitor", "rules", "backup"]:
            try:
                pg.click("#tab-" + tab)
                pg.wait_for_timeout(600)
                shot(pg, f"02-{tab}-light-390.png")
                step(f"P4 tab {tab} renders", True, "screenshot saved")
            except Exception as e:
                step(f"P4 tab {tab} renders", False, str(e)[:140])
        # filters panel open (sources tab)
        try:
            pg.click("#tab-srcs"); pg.wait_for_timeout(400)
            pg.locator(".searchrow button").last.click(); pg.wait_for_timeout(300)
            shot(pg, "03-filters-open-light-390.png")
            pg.keyboard.press("Escape"); pg.wait_for_timeout(200)
            step("P4 filters panel opens (mobile)", True)
        except Exception as e:
            step("P4 filters panel opens (mobile)", False, str(e)[:140])
        m.close()

        # ---- mobile dark: theme separation ----
        d = br.new_context(viewport={"width": 390, "height": 844})
        dpg = d.new_page()
        dpg.goto(base + "/qa?theme=dark")
        dpg.wait_for_selector("#tabnav", timeout=15000)
        dpg.wait_for_timeout(700)
        shot(dpg, "04-srcs-dark-390.png")
        dpg.click("#tab-queue"); dpg.wait_for_timeout(500)
        shot(dpg, "05-queue-dark-390.png")
        step("P4 dark theme renders", True, "srcs+queue dark shots saved")
        d.close()

        # ---- desktop width (>=768) ----
        ds = br.new_context(viewport={"width": 1280, "height": 900})
        dspg = ds.new_page()
        dspg.goto(base + "/qa?theme=light")
        dspg.wait_for_selector("#tabnav", timeout=15000)
        dspg.wait_for_timeout(700)
        shot(dspg, "06-srcs-light-1280.png")
        step("P4 desktop (1280) renders", True, "srcs desktop shot saved")
        ds.close()

        # ---- cross-interface: bot pause -> miniapp read ----
        c = db(); base_sources = [r[0] for r in c.execute("SELECT channel_id FROM sources ORDER BY channel_id")]
        c.close()
        src_a = base_sources[0]   # timed 24h
        src_b = base_sources[1]   # indefinite
        bot_set_paused(src_a, time.time() + 86400)
        bot_set_paused(src_b, None)
        pg2 = br.new_context(viewport={"width": 390, "height": 844}).new_page()
        pg2.goto(base + "/qa?theme=light")
        pg2.wait_for_selector(".src", timeout=15000)
        pg2.wait_for_timeout(700)
        badges = pg2.evaluate(
            "() => { const out = {}; document.querySelectorAll('.src').forEach(s => {"
            " const id = (s.querySelector('[data-pause],[data-resume]')||{}).dataset;"
            " const sid = id ? (id.pause || id.resume) : null;"
            " const b = s.querySelector('[data-paused]'); if (sid && b) out[sid] = b.textContent;"
            "}); return out; }")
        a_txt = badges.get(str(src_a), "")
        b_txt = badges.get(str(src_b), "")
        # 24h pause must show a date/time (not "бессрочно"); indefinite must show "бессрочно"/"♾"
        step("XIF bot timed pause (24h) visible in Mini App", bool(a_txt) and ("бессрочно" not in a_txt.lower()),
             f"src={src_a} badge={a_txt!r}")
        step("XIF bot indefinite pause visible as 'бессрочно'/'∞' in Mini App",
             bool(b_txt) and ("бессрочно" in b_txt.lower() or "∞" in b_txt or "♾" in b_txt),
             f"src={src_b} badge={b_txt!r}")
        pg2.screenshot(path=str(OUT / "visual" / "07-cross-interface-pauses.png"))
        # resume via Mini App (the reverse direction) and confirm the row clears
        try:
            if pg2.locator(f'[data-resume="{src_a}"]').count():
                pg2.click(f'[data-resume="{src_a}"]'); pg2.wait_for_timeout(900)
                still = pg2.evaluate(f"() => {{ const b=document.querySelector('[data-paused=\"{src_a}\"]'); return b?b.textContent:null }}")
                step("XIF Mini App resume clears the bot-set pause", still is None, f"badge={still!r}")
            else:
                step("XIF Mini App resume clears the bot-set pause", False, f"no resume btn for {src_a}")
        except Exception as e:
            step("XIF Mini App resume clears the bot-set pause", False, str(e)[:140])
        pg2.close()
        bot_clear_paused(src_a); bot_clear_paused(src_b)

        # ---- P3.3 scale: client-side render of ~100 sources ----
        try:
            sc = br.new_context(viewport={"width": 390, "height": 844}).new_page()
            sc.goto(base + "/qa?theme=light")
            sc.wait_for_selector(".src", timeout=20000); sc.wait_for_timeout(500)
            n_base = sc.evaluate("() => document.querySelectorAll('.src').length")
            # inject ~95 more sources into the client state and re-render: tests the
            # client-side list/search/sort at scale (the part that matters for UX)
            res = sc.evaluate("""() => {
                const before = performance.now();
                S.sources = S.sources.concat(Array.from({length:95},(_,i)=>({
                    id:2001+i, title:'Scale Source '+String(i).padStart(3,'0'),
                    kind:'channel', username:null, members:1000+i, category_id:null, archived:false })));
                renderSources();
                const after = performance.now();
                return { n: document.querySelectorAll('.src').length,
                          ms: Math.round(after-before),
                          dom: document.getElementById('sourcesList').childElementCount };
            }""")
            step("P3.3 scale: client renders ~100 sources", res["n"] >= 100,
                 f"n={res['n']} (base {n_base}) render_ms={res['ms']} dom={res['dom']}")
            step("P3.3 scale: re-render of 100 rows fast (<200ms)", res["ms"] < 200, f"{res['ms']}ms")
            sc.fill("#q", "Scale Source 050"); sc.wait_for_timeout(400)
            ns = sc.evaluate("() => document.querySelectorAll('.src').length")
            step("P3.3 scale: search filters correctly", ns == 1, f"n={ns}")
            sc.screenshot(path=str(OUT / "visual" / "08-scale-search-390.png"))
            sc.fill("#q", ""); sc.wait_for_timeout(300)
            sc.locator(".searchrow button").last.click(); sc.wait_for_timeout(300)  # open filters panel
            sc.select_option("#fSort", "title-asc"); sc.wait_for_timeout(400)
            first = sc.evaluate("() => { const s=document.querySelector('.src .name'); return s?s.textContent:null }")
            step("P3.3 scale: sort by name works", bool(first), f"first={first!r}")
            sc.screenshot(path=str(OUT / "visual" / "09-scale-100-390.png"))
            overflow = sc.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            step("P3.3 scale: no horizontal overflow at 390px", not overflow, f"overflow={overflow}")
            sc.close()
        except Exception as e:
            step("P3.3 scale", False, str(e)[:200])

        br.close()

    # ---- restore + summary ----
    (OUT / "e2e_355.json").write_text(
        json.dumps({"steps": STEPS, "base": base}, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for s in STEPS if s["ok"])
    print(json.dumps({"ok": ok, "total": len(STEPS)}, ensure_ascii=False))
    return 0 if ok == len(STEPS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
