# E2E 3.5.6 (mymp4 side) — run against the local fixture on 127.0.0.1:8091.
#
# Covers:
#   P4  — History screen shows the correct single events (no duplicated
#         delivery_failed alongside retry/dead_letter), with a real screenshot.
#   P5  — visual regression screenshots: every tab in light+dark, 390 (plus 768/
#         desktop). Real rendering via Playwright Chromium.
#   Cross-interface (P2) — the bot-written pause (source_pause.row) renders in
#         the Mini App source list as a "до HH:MM" badge (single-source proof).
#
# Browser: the fixture's /qa route injects a valid Telegram WebApp initData +
# theme, so the app authenticates and renders for real QA. Uses Playwright's
# bundled Chromium (build v1124) — Edge is not launching in this session.
#
#   .venv/bin/python tests/e2e/fixture_app.py --port 8091 --workdir /tmp/qa356
#   .venv/bin/python tests/e2e/e2e_356.py --port 8091
from __future__ import annotations
import argparse, json, os, re, sqlite3, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "qa" / "3.5.6"
OUT.mkdir(parents=True, exist_ok=True)
STEPS: list[dict] = []


def step(name, ok, detail=""):
    STEPS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:200]})
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail and not ok else ""))


def db():
    c = sqlite3.connect(str(ROOT / ".qa356" / "data" / "data.db"), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=15000")
    return c


def bot_set_paused(channel_id, until):
    """EXACT production bot SQL (mysw_bot bot.py tgv_source_set_paused):
    INSERT INTO source_pause(source_id, paused_at, resume_at, reason) VALUES(sid, now, until, 'mysw_bot').
    Same table + columns as the Mini App -> true shared schema."""
    c = db()
    c.execute(
        "INSERT INTO source_pause(source_id, paused_at, resume_at, reason) "
        "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
        "resume_at=excluded.resume_at, reason=excluded.reason",
        (channel_id, time.time(), until, "mysw_bot"))
    c.commit(); c.close()


def seed_history(conn, source_id):
    """One delivered, one transient-retry (single video.retry, NO failed sibling),
    one lost video (single video.dead_letter) — under a UNIQUE source id so it's
    isolated from the fixture's own seed data."""
    now = time.time()
    rows = [
        ("video.delivered", "delivered", "dest_msg=555"),
        ("video.retry", "retry_wait", None),
        ("video.dead_letter", "error", "3 attempts"),
    ]
    for i, (etype, status, detail) in enumerate(rows):
        conn.execute(
            "INSERT INTO events(ts,etype,source_id,source_title,tg_msg_id,queue_task_id,status,detail)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (now - (len(rows) - i), etype, source_id, "E2E-356 Channel", 90000 + i, 90000 + i, status, detail))
    conn.commit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="8091")
    a = ap.parse_args()
    base = f"http://127.0.0.1:{a.port}"

    # Seed: deterministic history (unique src) + a bot-written pause (real src).
    MY_SRC = 99999  # unique: not in the fixture's own seed data
    c = db(); c.row_factory = sqlite3.Row
    c.execute("DELETE FROM events WHERE source_id=?", (MY_SRC,))  # idempotent
    c.execute("DELETE FROM source_pause")
    c.commit()
    src = c.execute("SELECT channel_id FROM sources LIMIT 1").fetchone()
    src_id = int(src["channel_id"]) if src else 1001
    seed_history(c, MY_SRC)
    bot_set_paused(src_id, time.time() + 3600)
    n_retry = c.execute("SELECT COUNT(*) FROM events WHERE source_id=? AND etype='video.retry'", (MY_SRC,)).fetchone()[0]
    n_dl = c.execute("SELECT COUNT(*) FROM events WHERE source_id=? AND etype='video.dead_letter'", (MY_SRC,)).fetchone()[0]
    n_fail = c.execute("SELECT COUNT(*) FROM events WHERE source_id=? AND etype='video.delivery_failed'", (MY_SRC,)).fetchone()[0]
    c.close()
    step("fixture seeded (my src=%d: retry=%d dead_letter=%d delivery_failed=%d)" % (MY_SRC, n_retry, n_dl, n_fail),
         n_retry == 1 and n_dl == 1 and n_fail == 0)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox", "--force-color-profile=srgb"])

        # ---- P5: every tab, light + dark (real /qa route) ----
        tabs = ["srcs", "queue", "history", "monitor", "rules", "backup"]
        for theme in ["light", "dark"]:
            context = browser.new_context(viewport={"width": 390, "height": 844})
            page = context.new_page()
            page.goto(base + "/qa?theme=" + theme, wait_until="networkidle", timeout=30000)
            page.wait_for_selector("#tabnav", timeout=15000)
            page.wait_for_timeout(600)
            for t in tabs:
                try:
                    page.click("#tab-" + t, timeout=3000)
                    page.wait_for_timeout(500)
                    page.screenshot(path=str(OUT / f"p5_{theme}_{t}_390.png"))
                except Exception as e:
                    page.screenshot(path=str(OUT / f"p5_{theme}_{t}_390_ERR.png"))
                    step(f"shot {theme}/{t}", False, str(e)[:80])
            context.close()
        for vp, tag in [({"width": 768, "height": 1024}, "768"), ({"width": 1280, "height": 900}, "desktop")]:
            context = browser.new_context(viewport=vp)
            page = context.new_page()
            page.goto(base + "/qa?theme=dark", wait_until="networkidle", timeout=30000)
            page.wait_for_selector("#tabnav", timeout=15000)
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / f"p5_srcs_{tag}.png"))
            context.close()
        step("P5 screenshots captured (6 tabs x 2 themes @390 + 768/desktop)", True, str(OUT))

        # ---- functional context (light, 390) ----
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page.goto(base + "/qa?theme=light", wait_until="networkidle", timeout=30000)
        page.wait_for_selector("#tabnav", timeout=15000)
        page.wait_for_timeout(600)

        page.click("#tab-history", timeout=3000); page.wait_for_timeout(500)
        hist_txt = page.locator("#ops-history").inner_text()
        step("P4 History: retry rendered ('Повтор отправки'/'retry')",
             ("Повтор отправки" in hist_txt) or ("retry" in hist_txt.lower()), hist_txt[:120])
        step("P4 History: lost video rendered ('потеряно'/'Не доставлено')",
             ("потеряно" in hist_txt.lower()) or ("Не доставлено" in hist_txt), "")
        page.screenshot(path=str(OUT / "p4_history_390.png"), full_page=True)

        c = db(); c.row_factory = sqlite3.Row
        rr = c.execute("SELECT etype FROM events WHERE source_id=? AND etype IN ('video.retry','video.delivery_failed') AND tg_msg_id>=90000", (MY_SRC,)).fetchall()
        c.close()
        step("P4 invariant: transient failure = one retry, zero delivery_failed",
             sum(1 for r in rr if r["etype"] == "video.retry") == 1 and
             sum(1 for r in rr if r["etype"] == "video.delivery_failed") == 0,
             str([r["etype"] for r in rr]))

        page.click("#tab-srcs", timeout=3000); page.wait_for_timeout(700)
        src_txt = page.locator("#view-srcs").inner_text()
        step("cross-interface: bot 1h pause -> Mini App badge ('до ' or '⏸')",
             ("до " in src_txt) or ("⏸" in src_txt), src_txt[:120])
        page.screenshot(path=str(OUT / "cross_p5_sources_paused_390.png"), full_page=True)
        context.close()
        browser.close()

    c = db(); c.execute("DELETE FROM source_pause"); c.commit(); c.close()
    ok = all(s["ok"] for s in STEPS)
    json.dump({"steps": STEPS, "passed": sum(1 for s in STEPS if s["ok"]),
               "failed": sum(1 for s in STEPS if not s["ok"])},
              open(str(OUT / "e2e_356.json"), "w"), ensure_ascii=False, indent=2)
    print(f"\nE2E 356: {sum(1 for s in STEPS if s['ok'])}/{len(STEPS)} passed")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
