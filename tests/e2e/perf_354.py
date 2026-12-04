"""Performance measurement for the tg-video Mini App (3.5.4, P2).

Measures document TTFB, asset loading, API calls and time-to-app-ready for the
local fixture and (optionally) the public URL, over several sequential runs so
a one-off 22s spike can be confirmed or ruled out. Uses browser performance
timing + the Network panel via Playwright.
"""
from __future__ import annotations
import argparse, json, os, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

LOCAL = "http://127.0.0.1:8091/qa?theme=light"
PUBLIC = "https://tg-video-proxy.andrey05812andrey05812.workers.dev/"

TIMING_JS = """() => {
  const n = performance.getEntriesByType('navigation')[0] || {};
  const res = performance.getEntriesByType('resource').map(r => ({
    name: r.name.split('?')[0].split('/').slice(-1)[0],
    type: r.initiatorType, start: Math.round(r.startTime), dur: Math.round(r.duration),
    size: r.transferSize
  }));
  return {
    ttfb: n.responseStart ? Math.round(n.responseStart) : null,
    domReady: n.domContentLoadedEventEnd ? Math.round(n.domContentLoadedEventEnd) : null,
    load: n.loadEventEnd ? Math.round(n.loadEventEnd) : null,
    transferKB: res.reduce((a, r) => a + (r.size || 0), 0) / 1024,
    resources: res
  };
}"""

def run(url, runs, use_auth):
    results = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True)
        for i in range(runs):
            ctx = br.new_context(viewport={"width": 390, "height": 844})
            pg = ctx.new_page()
            t0 = time.time()
            api_calls = []
            def on_resp(r):
                if "/api/" in r.url:
                    api_calls.append({"url": r.url.split("?")[0].split(":8091")[-1].split("/api/")[0] + "/api/" + r.url.split("/api/")[-1][:40], "ms": None})
            def on_req(r):
                pass
            pg.on("response", lambda r: (lambda u: api_calls.append(u) if "/api/" in u else None)(r.url))
            try:
                pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                t_dom = time.time() - t0
                try:
                    pg.wait_for_selector("#tabnav", timeout=15000)
                except Exception:
                    pass
                t_ready = time.time() - t0
                timing = pg.evaluate(TIMING_JS)
                n_api = len(api_calls)
            except Exception as e:
                timing = {"error": str(e)[:120]}
                t_dom = t_ready = round(time.time() - t0, 2)
                n_api = 0
            results.append({
                "run": i + 1,
                "wall_dom_s": round(t_dom, 2),
                "wall_ready_s": round(t_ready, 2),
                "ttfb_ms": timing.get("ttfb"),
                "domready_ms": timing.get("domReady"),
                "load_ms": timing.get("load"),
                "transfer_kb": round(timing.get("transferKB") or 0, 1),
                "api_calls": n_api,
                "n_resources": len(timing.get("resources", [])),
            })
            ctx.close()
            time.sleep(0.4)
        br.close()
    return results

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--runs", type=int, default=4)
    ap.add_argument("--out", default="docs/qa/3.5.4/perf")
    a = ap.parse_args(); out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    local = run(LOCAL, a.runs, True)
    pub = run(PUBLIC, a.runs, False)
    data = {"local_fixture": local, "public": pub,
            "local_url": LOCAL, "public_url": PUBLIC,
            "note": "cold run is run 1 (fresh context); runs 2+ reuse DNS/TCP/TLS"}
    (out / "perf.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
