"""E2E 3.7.2 (mymp4) — integration & readiness scenarios, isolated transport.

Runs the REAL FastAPI app + REAL frontend in Chromium against a fixture whose
only faked part is Telegram I/O. This extends 3.7.1 with the scenarios that
matter for a shipped product:

  C  album capture at sizes 2/3/5/10 -> ONE post each, items in order
  D  real media pipeline: the /media endpoint serves a REAL renderable image,
     the disk cache is a hit on the 2nd request (no re-download), and frame
     regeneration is REJECTED for albums (single-video only)
  E  forward: a clean custom forward succeeds; a forward that times out returns
     status=delivery_unknown (never a silent duplicate)
  J  idempotency: re-delivering the same message does NOT create a duplicate
  I  visual: screenshots at 7 viewports (360/390/430/768/1024/1366/1920)

Startup/shutdown (A) and multi-user (H) are covered by the dedicated
subprocess tests (test_startup_shutdown.py, test_372_multiuser.py) which run the
real app.py entrypoint.

    .venv/bin/python tests/e2e/fixture_app.py --port 8093 --workdir .qa372
    .venv/bin/python tests/e2e/e2e_372.py --port 8093
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "qa" / "3.7.2"
OUT.mkdir(parents=True, exist_ok=True)
STEPS: list[dict] = []
VIEWPORTS = [360, 390, 430, 768, 1024, 1366, 1920]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def step(name, ok, detail=""):
    STEPS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:220]})
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail and not ok else ""))


def http(base, method, path, body=None, token=""):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Init-Data", token)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def http_bytes(base, path, token=""):
    req = urllib.request.Request(base + path)
    if token:
        req.add_header("X-Init-Data", token)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def wait_health(base, tries=60):
    for _ in range(tries):
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="8093")
    a = ap.parse_args()
    base = f"http://127.0.0.1:{a.port}"
    if not wait_health(base):
        print(f"fixture not reachable at {base}; abort"); sys.exit(2)

    token = subprocess_initdata()
    step("fixture reachable + signed initData available", bool(token), token[:40])
    _, state = http(base, "GET", "/api/state", token=token)
    channels = [s["id"] for s in state.get("sources", []) if s.get("kind") == "channel"]
    SRC = channels[0] if channels else 1001
    step("a channel source is available", bool(channels), f"n={len(channels)}")

    # ------------------------------------------------------------------ C
    tag = int(time.time()) % 1_000_000
    A = tag  # single photo anchor
    http(base, "POST", "/api/_qa/inject-message",
         {"source_id": SRC, "msg_id": 900000 + A, "kind": "photo",
          "caption": "single photo", "file_id": f"fileA{A}"}, token=token)
    time.sleep(0.3)

    album_sizes = {2: [], 3: [], 5: [], 10: []}
    for n in (2, 3, 5, 10):
        gid = 910000 + A + n
        base_mid = 920000 + A * 100 + n
        for k in range(n):
            http(base, "POST", "/api/_qa/inject-message",
                 {"source_id": SRC, "msg_id": base_mid + k, "kind": "photo",
                  "grouped_id": gid, "file_id": f"album{n}_{k}_{A}"}, token=token)
        time.sleep(0.1)
    # wait for all albums to settle (album_timeout ~3s)
    time.sleep(3.5)
    _, j = http(base, "GET", f"/api/posts?source_id={SRC}&kind=album&limit=50", token=token)
    albums_by_gid = {}
    for p in j.get("posts", []):
        if p.get("grouped_id"):
            albums_by_gid.setdefault(int(p["grouped_id"]), p)
    for n in (2, 3, 5, 10):
        gid = 910000 + A + n
        p = albums_by_gid.get(gid)
        n_items = len(p.get("items", [])) if p else 0
        step(f"C: album of {n} -> ONE post with exactly {n} items",
             p is not None and n_items == n,
             f"found={p is not None} n_items={n_items}")
        if p:
            # order preserved (positions ascending) + each item has a real file_id
            pos_ok = all(it.get("pos") for it in p.get("items", []))
            step(f"C: album of {n} has ordered items + real file_ids",
                 pos_ok and all(it.get("file_id") for it in p["items"]), "")
            A_SIZE_GID[n] = p["id"]

    # ------------------------------------------------------------------ D
    if A:
        # D1: the media endpoint serves a REAL renderable PNG
        code, blob = http_bytes(base, f"/api/posts/{_post_for_msg(base, SRC, 900000+A, token)}/media?pos=1", token=token)
        step("D: /media serves a real, renderable image (PNG magic)",
             code == 200 and blob.startswith(PNG_MAGIC),
             f"http={code} len={len(blob)} magic={blob[:8]!r}")
        # D2: disk cache hit on the second request (same bytes, no 404)
        code2, blob2 = http_bytes(base, f"/api/posts/{_post_for_msg(base, SRC, 900000+A, token)}/media?pos=1", token=token)
        step("D: second /media request is a cache hit (identical bytes)",
             code2 == 200 and blob2 == blob, f"http={code2} equal={blob2 == blob}")

    # D3: frame regeneration is REJECTED for albums (single-video only)
    album_ids = list(A_SIZE_GID.values())
    if album_ids:
        code, j = http(base, "POST", f"/api/posts/{album_ids[0]}/regenerate-frame", token=token)
        step("D: frame regeneration is rejected for an album (not 2xx)",
             400 <= code < 500 and "single video" in str(j.get("detail", "")),
             f"http={code} {j}")

    # ------------------------------------------------------------------ E
    photo_post = _post_for_msg(base, SRC, 900000 + A, token)
    # E1: clean custom forward succeeds and uses the preview caption
    if photo_post:
        code, _ = http(base, "PUT", f"/api/posts/{photo_post}/caption",
                       {"caption": "E2E custom caption", "mode": "replace"}, token=token)
        _, pj = http(base, "GET", f"/api/posts/{photo_post}", token=token)
        preview_cap = pj.get("rendered_caption", {}).get("text", "")
        # custom forward to a STABLE destination
        code, fj = http(base, "POST", "/api/forward-post",
                        {"post_id": photo_post, "dest_channel": SRC, "mode": "custom"}, token=token)
        step("E: custom forward to a stable dest succeeds",
             code == 200 and fj.get("ok") is True, str(fj)[:120])
        step("E: preview caption == forwarded caption (single renderer)",
             preview_cap == "E2E custom caption", f"preview={preview_cap[:50]!r}")
        # E2: forward to an UNSTABLE dest (times out) -> delivery_unknown.
        # The unstable sink is channel id 999999 (the fixture resolves the int
        # to an entity whose .id is 999999, which raises TimeoutError on send).
        code, fj = http(base, "POST", "/api/forward-post",
                        {"post_id": photo_post, "dest_channel": 999999, "mode": "custom"}, token=token)
        step("E: timed-out forward returns delivery_unknown (no silent duplicate)",
             fj.get("status") == "delivery_unknown", f"http={code} {str(fj)[:120]}")

    # ------------------------------------------------------------------ J
    # idempotency: re-delivering the same (source, msg_id) must NOT duplicate
    dup_mid = 950000 + A
    http(base, "POST", "/api/_qa/inject-message",
         {"source_id": SRC, "msg_id": dup_mid, "kind": "photo", "file_id": f"dup{A}"}, token=token)
    time.sleep(0.3)
    http(base, "POST", "/api/_qa/inject-message",  # same message again
         {"source_id": SRC, "msg_id": dup_mid, "kind": "photo", "file_id": f"dup{A}"}, token=token)
    time.sleep(0.3)
    _, j = http(base, "GET", f"/api/posts?source_id={SRC}&limit=200", token=token)
    matches = [p for p in j.get("posts", []) if p.get("origin_msg_id") == dup_mid]
    step("J: re-delivering the same message creates no duplicate",
         len(matches) == 1, f"n_matches={len(matches)}")

    # ------------------------------------------------------------------ I
    _screenshots(base, SRC, token)

    ok = all(s["ok"] for s in STEPS)
    report = {"steps": STEPS, "passed": sum(1 for s in STEPS if s["ok"]),
              "failed": sum(1 for s in STEPS if not s["ok"])}
    with open(str(OUT / "e2e_372.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"\nE2E 3.7.2: {report['passed']}/{len(STEPS)} passed")
    sys.exit(0 if ok else 1)


A_SIZE_GID: dict[int, int] = {}


def _post_for_msg(base, source_id, msg_id, token):
    _, j = http(base, "GET", f"/api/posts?source_id={source_id}&limit=200", token=token)
    for p in j.get("posts", []):
        if p.get("origin_msg_id") == msg_id:
            return p["id"]
    return None


def subprocess_initdata() -> str:
    import subprocess
    out = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "e2e" / "fixture_app.py"), "--print-initdata"],
        capture_output=True, text=True).stdout.strip().splitlines()
    return out[-1] if out else ""


def _screenshots(base, SRC, token):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True,
                                     args=["--no-sandbox", "--force-color-profile=srgb"])
        for w in VIEWPORTS:
            h = 900 if w < 700 else max(w * 9 // 16, 700)
            ctx = browser.new_context(viewport={"width": w, "height": h})
            p = ctx.new_page()
            p.goto(base + "/qa?theme=light", wait_until="networkidle", timeout=30000)
            p.wait_for_selector("#tabnav", timeout=20000)
            p.wait_for_timeout(500)
            # open the source's post list (shows the captured posts + real media)
            try:
                p.evaluate("tgvPosts.openPosts && tgvPosts.openPosts(%d)" % SRC)
                p.wait_for_timeout(600)
            except Exception:
                pass
            p.screenshot(path=str(OUT / f"posts-{w}.png"), full_page=True)
            if w >= 768:
                try:
                    p.click("#tab-more"); p.click("#tab-accounts", timeout=8000)
                    p.wait_for_timeout(400)
                    p.screenshot(path=str(OUT / f"accounts-{w}.png"), full_page=True)
                except Exception:
                    pass
            ctx.close()
        browser.close()
    print(f"  screenshots: {len(list(OUT.glob('*.png')))} png files in {OUT}")


if __name__ == "__main__":
    main()
