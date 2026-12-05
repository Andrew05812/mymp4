"""P3/P4 visual E2E (3.5.8): confirm a failed/uncertain album is shown to the
user as an HONEST `delivery_unknown` state (needs manual confirm), NOT a fake
"will auto-retry".

Two deterministic checks (no real Telegram):
1. Frontend function level: the real ui-ops.js `tgvEventLabel/tgvEventHint/
   tgvHistoryRow` render `video.retry`+status=delivery_unknown with the manual
   label/hint and WITHOUT the auto-retry hint.
2. Queue (demo page): a delivery_unknown task shows "Доставка неясна" + the
   manual "Отправить ещё раз" button.
Screenshots saved as visual proof.
"""
from __future__ import annotations
import os, sys, tempfile

BASE = "http://127.0.0.1:8092"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "..", "docs", "qa", "3.5.8")
os.makedirs(OUT, exist_ok=True)

HARNESS = """<!doctype html><html><head><meta charset="utf-8">
<script src="/static/ui-ops.js"></script></head><body>
<div id="r1"></div><div id="r2"></div>
<script>
document.getElementById('r1').innerHTML = tgvHistoryRow({
  etype:'video.retry', status:'retry_wait', source_title:'Kino',
  error:'FloodWait 120', ts:1796450848});
document.getElementById('r2').innerHTML = tgvHistoryRow({
  etype:'video.retry', status:'delivery_unknown', source_title:'358 Album',
  detail:'Результат отправки не подтверждён',
  error:'album send unconfirmed: timeout: ack lost', ts:1796450848});
window.__L = tgvEventLabel('video.retry','delivery_unknown');
window.__H = tgvEventHint('video.retry','delivery_unknown');
</script></body></html>"""


def main():
    results = []
    def step(name, ok, extra=""):
        results.append((name, bool(ok), extra))
        print(("  PASS " if ok else "  FAIL ") + name + (f" ({extra})" if extra else ""))

    from playwright.sync_api import sync_playwright
    # write harness to a temp http-reachable static location
    harness_path = os.path.join(HERE, "..", "..", "static", "qa358_harness.html")
    with open(harness_path, "w", encoding="utf-8") as f:
        f.write(HARNESS)

    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True, args=["--no-sandbox"])
        # --- 1. function-level: History row rendering ---
        for px, (w, h) in [("390", (390, 700)), ("768", (768, 900))]:
            ctx = br.new_context(viewport={"width": w, "height": h})
            pg = ctx.new_page()
            pg.goto(f"{BASE}/static/qa358_harness.html", wait_until="networkidle", timeout=20000)
            pg.wait_for_timeout(250)
            res = pg.evaluate("""() => ({
                L: window.__L, H: window.__H,
                r1: document.getElementById('r1').innerText,
                r2: document.getElementById('r2').innerText,
            })""")
            step(f"Hist {px}px: delivery_unknown label 'Доставка не подтверждена'",
                 res["L"] == "Доставка не подтверждена", res["L"])
            step(f"Hist {px}px: manual hint present",
                 "Проверьте результат вручную" in res["H"] and "Отправить ещё раз" in res["H"], "")
            step(f"Hist {px}px: row shows manual hint",
                 "Проверьте результат вручную" in res["r2"], res["r2"][:60].replace("\n", " "))
            step(f"Hist {px}px: row NOT auto-retry hint",
                 "будет повторена автоматически" not in res["r2"], "")
            step(f"Hist {px}px: retry_wait row still auto-retry (unchanged)",
                 "будет повторена автоматически" in res["r1"], "")
            pg.screenshot(path=os.path.join(OUT, f"history-delivery-unknown_{px}.png"),
                          full_page=True)
            ctx.close()
        # --- 2. Queue (demo page): delivery_unknown task state + manual button ---
        ctx = br.new_context(viewport={"width": 390, "height": 844})
        pg = ctx.new_page()
        pg.goto(f"{BASE}/qa?theme=light", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector("#tabnav", timeout=15000); pg.wait_for_timeout(400)
        pg.click("#tab-queue"); pg.wait_for_timeout(600)
        qhtml = pg.locator("#ops-queue").inner_text()
        # The demo seed includes a delivery_unknown task (3.5.6 fixture).
        step("Queue: 'Доставка неясна' label present", "Доставка неясна" in qhtml, "")
        step("Queue: manual 'Отправить ещё раз' available", "Отправить ещё раз" in qhtml, "")
        pg.screenshot(path=os.path.join(OUT, "queue-delivery-unknown_390.png"), full_page=True)
        ctx.close()
        br.close()

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\nE2E 358 album-unknown: {passed}/{total} passed")
    # clean harness
    try:
        os.remove(harness_path)
    except OSError:
        pass
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
