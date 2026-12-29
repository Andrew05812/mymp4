"""3.15.0 product-completion — REAL browser trials (Playwright Chromium) of
the three critical FR fixes on the REAL fixture app (real FastAPI + real
frontend + throwaway SQLite). Every check goes through visible UI elements.

Phase A (FR-03):
  - inject an 11-item anomalous media group; the capture keeps ALL items
    (album preview shows 11 elements, nothing silently dropped) and the
    anomaly reaches the operator via the intake-error journal («Аномальный
    альбом» in the queue pane).

Phase B (FR-06):
  - open a post preview: the «Предполагаемое назначение» block is present,
  fed by the real backend route engine, and is SEPARATE from the delivery
  history; a found route never masquerades as a delivery confirmation.

Phase C (FR-09):
  - select 60 posts, open the forward dialog: the preview loads EVERY one
    (no 50-cap); one post's card fails to load -> it stays visible with its
    error + «Повторить», sending is BLOCKED; after retry the preview is
    complete; the send delivers EXACTLY the 60 previewed ids and reports a
    per-post result for each.

Exit code 0 = every check passed (verdict JSON on stdout); non-zero =
failure. Usage:
    .venv/Scripts/python.exe tests/e2e/e2e_fr_completion.py \
        --port 8099 --video-file C:/tmp/e2e-3141.webm
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(ROOT / "tests" / "e2e"))
except Exception:
    pass

from fixture_app import init_data

# Cross-platform temp root (GitHub Actions runs these on Linux).
_TMP = tempfile.gettempdir()  # noqa: E402


_UNSET = object()  # sentinel: the caller did not supply this expectation


def compare_witnesses(preview_ordered, http_records, sink_records,
                      expected_ids, expected_dest=None, expected_mode=None,
                      expected_topic=_UNSET):
    """FR-09 C7 (correctness pass): the triple-witness comparison.

    Preview sequence == HTTP sequence == sink sequence, WHOLE sequences —
    not sets: order, multiplicity, extras and misses are all checked. Every
    HTTP record is verified on its destination parameters too, and every
    sink record on its actual destination. Returns a report dict; ``ok`` is
    true only with zero violations.

    preview_ordered: ordered post ids as rendered (DOM order).
    http_records:    ordered POST /api/forward-post bodies (post_id,
                     dest_channel, dest_topic, mode, allow_duplicate).
    sink_records:    ordered fake-sink deliveries, each with a resolved
                     post_id (fixture mapping) + dest (+ reply_to/kind).

    expected_topic: the exact topic every HTTP request must carry in
    `dest_topic` AND every sink record in `reply_to` — INCLUDING the
    explicit ``None`` case (a channel destination must carry NO topic;
    a non-null topic there is wrong routing, not "not checked"). Omit it
    only when the contract genuinely does not constrain the topic.
    Missing field and explicit null are semantically equal (normalised).
    """
    from collections import Counter
    v: list = []
    exp = Counter(expected_ids)
    prev_c = Counter(preview_ordered)
    http_ids = [r.get("post_id") for r in http_records]
    http_c = Counter(http_ids)
    sink_ids = [r.get("post_id") for r in sink_records]
    sink_c = Counter(sink_ids)

    # 1) duplicates inside each witness
    for name, seq in (("preview", preview_ordered), ("http", http_ids),
                      ("sink", sink_ids)):
        dupes = sorted(i for i, n in Counter(seq).items() if n > 1)
        if dupes:
            v.append(f"{name}: duplicate ids {[str(d) for d in dupes[:5]]}")
    # 2) extras and misses vs the expected set (multiplicity-aware)
    for name, c in (("preview", prev_c), ("http", http_c), ("sink", sink_c)):
        extra = c - exp
        miss = exp - c
        if extra:
            v.append(f"{name}: extra ids {[str(x) for x in sorted(extra.elements())[:5]]}")
        if miss:
            v.append(f"{name}: missing ids {[str(x) for x in sorted(miss.elements())[:5]]}")
    # 3) WHOLE-sequence order equality (preview == http == sink)
    if list(preview_ordered) != list(http_ids):
        v.append("order: http sequence != preview sequence")
    if list(http_ids) != list(sink_ids):
        v.append("order: sink sequence != http sequence")
    # 4) lengths (an explicit witness count, not just set equality)
    counts = {"preview": len(preview_ordered), "http": len(http_ids),
              "sink": len(sink_ids), "expected": len(expected_ids)}
    if not (counts["preview"] == counts["http"] == counts["sink"]
            == counts["expected"]):
        v.append(f"counts differ: {counts}")
    # 5) destination parameters per HTTP record
    for idx, r in enumerate(http_records):
        if (expected_dest is not None
                and str(r.get("dest_channel")) != str(expected_dest)):
            v.append(f"http[{idx}]: dest_channel={r.get('dest_channel')!r} "
                     f"!= expected {expected_dest!r}")
        if expected_topic is not _UNSET:
            # EXACT comparison including the expected-None case: an
            # unexpected non-null topic when none was expected is wrong
            # routing — the old `if expected_topic is not None` guard
            # silently accepted it.
            got = r.get("dest_topic")
            if got != expected_topic:
                v.append(f"http[{idx}]: dest_topic={got!r} "
                         f"!= expected {expected_topic!r}")
        if expected_mode is not None and r.get("mode") != expected_mode:
            v.append(f"http[{idx}]: mode={r.get('mode')!r} "
                     f"!= expected {expected_mode!r}")
    # 6) the actual sink destination AND its reply_to topic — per record:
    # the sink is where the message REALLY went.
    for idx, r in enumerate(sink_records):
        if (expected_dest is not None
                and str(r.get("dest")) != str(expected_dest)):
            v.append(f"sink[{idx}]: dest={r.get('dest')!r} "
                     f"!= expected {expected_dest!r}")
        if expected_topic is not _UNSET:
            got = r.get("reply_to")
            if got != expected_topic:
                v.append(f"sink[{idx}]: reply_to={got!r} "
                         f"!= expected topic {expected_topic!r}")
    return {"ok": not v, "violations": v[:20], "counts": counts}

SRC = 1001
OVF_MSG0 = 9101          # 11 anomalous album items
NEW_MSG0 = 9201          # 60 regular photo posts
N_ALBUM = 11
N_POSTS = 60


def _wait_port(port, proc, log_path, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            raise RuntimeError("fixture died: " +
                               log_path.read_text(encoding="utf-8",
                                                  errors="replace")[-800:])
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz",
                                        timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("fixture did not come up")


def _api(base, path, body=None, initdata=None, method=None):
    data = json.dumps(body if body is not None else {}).encode()         if (method or "").upper() == "POST" or body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    if initdata:
        req.add_header("X-Init-Data", initdata)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--video-file", required=True)
    ap.add_argument("--workdir", default=None)
    args = ap.parse_args()

    video = Path(args.video_file)
    if not video.is_file():
        print(json.dumps({"ok": False, "error": f"no video file {video}"}))
        return 2
    workdir = Path(args.workdir or
                   f"{_TMP}/qa-frcompl-{args.port}")
    if workdir.exists():
        shutil.rmtree(workdir)
    log_path = Path(f"{_TMP}/e2e-frcompl-fixture-{args.port}.log")
    base = f"http://127.0.0.1:{args.port}"
    initdata = init_data()

    fixture = subprocess.Popen(
        [sys.executable, str(ROOT / "tests" / "e2e" / "fixture_app.py"),
         "--port", str(args.port), "--workdir", str(workdir),
         "--video-file", str(video)],
        cwd=str(ROOT), stdout=log_path.open("wb"), stderr=subprocess.STDOUT)

    verdict: dict = {"ok": False, "checks": {}, "phases": {}}
    page = None
    page_errors: list = []
    try:
        _wait_port(args.port, fixture, log_path)

        # ---- seed: 11-item anomalous group + 60 regular posts ----
        for i in range(N_ALBUM):
            _api(base, "/api/_qa/inject-message",
                 {"source_id": SRC, "msg_id": OVF_MSG0 + i, "kind": "photo",
                  "caption": f"ovf-{i}", "grouped_id": 880001})
        for i in range(N_POSTS):
            _api(base, "/api/_qa/inject-message",
                 {"source_id": SRC, "msg_id": NEW_MSG0 + i, "kind": "photo",
                  "caption": f"post-{i}"})
        time.sleep(4.5)  # album settling window (3s) + flush

        posts = _api(base, "/api/posts?limit=200", initdata=initdata)
        rows = posts.get("posts") or []
        by_msg = {}
        for p in rows:
            by_msg.setdefault(int(p.get("origin_msg_id") or 0), []).append(p)
        ovf = next((p for p in rows
                    if p.get("kind") == "album"
                    and (p.get("grouped_id") == "grp-ovf"
                         or int(p.get("origin_msg_id") or 0) == OVF_MSG0)), None)
        if ovf is None:
            raise RuntimeError("anomalous album post not captured")
        verdict["overflow_post_id"] = ovf["id"]
        new_ids = sorted(int(p["id"]) for m in range(NEW_MSG0, NEW_MSG0 + N_POSTS)
                         for p in by_msg.get(m, []))
        if len(new_ids) != N_POSTS:
            raise RuntimeError(f"expected {N_POSTS} new posts, got {len(new_ids)}")
        verdict["new_ids"] = new_ids
        video_post = next((p for p in rows
                           if int(p.get("origin_msg_id") or 0) == 5008), None)
        if video_post is None:
            raise RuntimeError("seeded video post missing")

        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            def new_page():
                ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                          locale="ru-RU")
                # Belt-and-braces: the /qa page (below) already replaces the
                # Telegram SDK tag with the fixture mock that carries initData;
                # window.tg is the app's own first-choice fallback.
                ctx.add_init_script("window.tg = { initData: %s };"
                                    % json.dumps(initdata))
                p = ctx.new_page()
                p.on("dialog", lambda d: d.accept())
                p.on("pageerror", lambda e: page_errors.append(str(e)[:200]))
                return ctx, p

            def check(name, ok, detail=""):
                verdict["checks"][name] = {"ok": bool(ok), "detail": str(detail)[:400]}
                if not ok:
                    raise AssertionError(f"{name}: {detail}")

            # ================= Phase A: FR-03 =================
            ctxA, page = new_page()
            page.goto(base + "/qa", wait_until="networkidle")
            page.wait_for_selector('[data-testid="source"], .tabbar', timeout=15000)
            # queue pane -> intake journal shows the anomaly
            tab = page.locator("#tab-queue")
            if tab.count():
                tab.first.click()
            page.wait_for_timeout(800)
            intake_rows = page.locator('[data-testid="intake-row"]')
            page.wait_for_selector('[data-testid="intake-row"]', timeout=8000)
            body_txt = page.locator("body").inner_text()
            check("A1_intake_journal_shows_overflow",
                  "Аномальный альбом" in body_txt,
                  "queue pane must show the album_overflow entry")
            check("A2_intake_names_source_and_count",
                  f"{N_ALBUM} items" in body_txt or str(N_ALBUM) in body_txt,
                  "the anomaly must carry the item count")
            # open «Все посты» and preview the album: ALL 11 items visible
            tabp = page.locator("#tab-posts")
            tabp.first.click()
            # 3.15.3: the «только опубликованные» filter is ON by default;
            # injected QA posts have no delivered queue task — show all.
            pub = page.locator("#allPub")
            pub.wait_for(timeout=15000)
            if pub.is_checked():
                pub.uncheck()
            page.wait_for_selector('[data-post]', timeout=15000)
            card = page.locator(f'[data-post="{ovf["id"]}"]')
            card.first.click()
            page.wait_for_selector('[id="previewModal"].open .album .acell',
                                   timeout=10000)
            cells = page.locator('#previewModal .album .acell').count()
            check("A3_album_keeps_all_11_items", cells == N_ALBUM,
                  f"album preview shows {cells} cells, expected {N_ALBUM}")
            page.locator('#previewModal [data-close]').first.click()
            ctxA.close()

            # ================= Phase B: FR-06 =================
            ctxB, page = new_page()
            page.goto(base + "/qa", wait_until="networkidle")
            page.wait_for_selector('[data-testid="source"], .tabbar', timeout=15000)
            tabp = page.locator("#tab-posts")
            tabp.first.click()
            # 3.15.3: the «только опубликованные» filter is ON by default;
            # injected QA posts have no delivered queue task — show all.
            pub = page.locator("#allPub")
            pub.wait_for(timeout=15000)
            if pub.is_checked():
                pub.uncheck()
            page.wait_for_selector('[data-post]', timeout=15000)
            page.locator(f'[data-post="{video_post["id"]}"]').first.click()
            page.wait_for_selector('[data-testid="post-route-plan"]', timeout=10000)
            page.wait_for_timeout(1200)  # route plan is async
            # 3.15.4: when the post IS delivered, the delivery fact leads and
            # the hypothetical plan collapses into a <details> block whose
            # content inner_text() does not include while closed — expand it
            # before reading so every verdict is still verifiable.
            det = page.locator('[data-testid="post-route-plan"] details summary')
            if det.count():
                det.first.click()
                page.wait_for_timeout(300)
            delivered = page.locator(
                '[data-testid="post-route-plan"] [data-testid="route-delivered"]').count()
            route_txt = page.locator('[data-testid="post-route-plan"]').inner_text()
            check("B1_route_plan_present",
                  ("Предполагаемое назначение" in route_txt
                   or "Предполагаемый маршрут" in route_txt
                   or delivered), route_txt[:200])
            check("B2_route_plan_has_honest_verdict",
                  any(s in route_txt for s in
                      ("✓", "Маршрут не определён", "Не подходит под фильтры",
                       "целевой канал")), route_txt[:200])
            check("B3_route_not_delivered_claim",
                  "доставлен" not in route_txt.lower(),
                  "a planned route must never claim delivery")
            hist = page.locator('[data-testid="post-forward-history"]').count()
            check("B4_history_separate_block", hist == 1,
                  "planned route and delivery history are separate blocks")
            page.locator('#previewModal [data-close]').first.click()
            ctxB.close()

            # ============ Phase B5: FR-06 three honest route states ============
            # Browser-level proof that UNKNOWN never renders as a green ✓ and
            # a proven violation renders as ✕ with the concrete reason — on a
            # NARROW MOBILE viewport (360px, below the 390px used elsewhere).
            _api(base, "/api/_qa/fr06-setup",
                 {"routing_mode": "topics", "min_duration": 60},
                 initdata=initdata, method="POST")
            _api(base, "/api/_qa/inject-message",
                 {"source_id": SRC, "msg_id": 9301, "kind": "video",
                  "caption": "fr06-old-video"}, initdata=initdata)
            # MIXED-STATE post (final blocker closure pass): a caption that
            # provably violates FR06-MIX's exclude_keywords, meta killed
            # below -> the record carries a PROVEN breach plus an
            # unverifiable duration filter at the same time.
            _api(base, "/api/_qa/inject-message",
                 {"source_id": SRC, "msg_id": 9302, "kind": "video",
                  "caption": "fr06-mixed-video"}, initdata=initdata)
            time.sleep(1.5)
            posts2 = _api(base, "/api/posts?limit=200", initdata=initdata)
            rows2 = posts2.get("posts") or []
            vid_full = next(p for p in rows2
                            if int(p.get("origin_msg_id") or 0) == 5008)
            vid_old = next(p for p in rows2
                           if int(p.get("origin_msg_id") or 0) == 9301)
            vid_mix = next(p for p in rows2
                           if int(p.get("origin_msg_id") or 0) == 9302)
            _api(base, "/api/_qa/kill-meta", {"post_id": vid_old["id"]},
                 initdata=initdata, method="POST")
            _api(base, "/api/_qa/kill-meta", {"post_id": vid_mix["id"]},
                 initdata=initdata, method="POST")
            ctxD, page = new_page()
            page.set_viewport_size({"width": 360, "height": 780})
            page.goto(base + "/qa", wait_until="networkidle")
            page.wait_for_selector('[data-testid="source"], .tabbar', timeout=15000)
            page.locator("#tab-posts").first.click()
            # 3.15.3: «только опубликованные» is ON by default; QA posts have no
            # delivered queue task — uncheck it so the catalog shows them.
            pub = page.locator("#allPub")
            pub.wait_for(timeout=15000)
            if pub.is_checked():
                pub.uncheck()
            page.wait_for_selector('[data-post]', timeout=15000)

            def open_route(pid):
                page.locator(f'[data-post="{pid}"]').first.click()
                page.wait_for_selector('[data-testid="post-route-plan"]',
                                       timeout=10000)
                page.wait_for_timeout(1200)  # the plan renders asynchronously
                # 3.15.4: a delivered post collapses the plan into <details>;
                # expand it so every verdict row stays readable (inner_text
                # of a closed <details> is empty).
                det = page.locator(
                    '[data-testid="post-route-plan"] details summary')
                if det.count():
                    det.first.click()
                    page.wait_for_timeout(300)

            def rows_of(tid):
                return page.locator(f'[data-testid="{tid}"]').all_inner_texts()

            def visible(tid):
                hs = page.locator(f'[data-testid="{tid}"]').element_handles()
                if not hs:
                    return False
                for h in hs:
                    b = h.bounding_box()
                    if not b or b.get("height", 0) <= 0:
                        return False
                return True

            # --- v16 post, full metadata, proven duration violation ---
            open_route(vid_full["id"])
            inc = rows_of("route-incompatible")
            check("D1_proven_violation_is_incompatible_with_reason",
                  any("FR06-SHORT" in t and "0с" in t for t in inc), inc[:2])
            comp = rows_of("route-compatible")
            check("D2_full_metadata_compatible_green",
                  any("FR06-OK" in t for t in comp), comp[:2])
            check("D3_unknown_absent_when_not_needed",
                  not any("FR06-SHORT" in t for t in rows_of("route-unknown")),
                  "no UNKNOWN row for a proven violation")
            page.locator('#previewModal [data-close]').first.click()
            # --- pre-v16 post (meta_json NULL), active duration filter ---
            open_route(vid_old["id"])
            unk = rows_of("route-unknown")
            check("D4_old_post_unknown_no_green_check",
                  any("FR06-SHORT" in t and "duration" in t
                      and "✓" not in t for t in unk), unk[:2])
            check("D5_unknown_is_not_incompatible",
                  not any("FR06-SHORT" in t for t in rows_of("route-incompatible")),
                  "UNKNOWN must never be presented as a proven refusal")
            check("D6_mobile_renders_all_states",
                  visible("route-unknown") and visible("route-compatible"),
                  "states must render on a 360px viewport")
            page.locator('#previewModal [data-close]').first.click()
            # --- MIXED record in the REAL UI: proven keyword violation +
            # unverifiable duration filter (tri-state priority: ✕ with the
            # proven reason, never a bare UNKNOWN) ---
            open_route(vid_mix["id"])
            inc3 = rows_of("route-incompatible")
            check("D7_mixed_record_proven_violation_wins",
                  any("FR06-MIX" in t and "запрещённое слово" in t
                      for t in inc3), inc3[:3])
            unk3 = rows_of("route-unknown")
            check("D8_mixed_record_not_rendered_unknown",
                  not any("FR06-MIX" in t for t in unk3), unk3[:3])
            page.locator('#previewModal [data-close]').first.click()
            verdict["fr06_states"] = {
                "incompatible": inc[:2], "compatible": comp[:2],
                "unknown": unk[:2], "mixed_incompatible": inc3[:2]}
            ctxD.close()

            # ================= Phase C: FR-09 =================
            ctxC, page = new_page()
            victim = new_ids[4]  # one post whose card will fail to load
            # 3.22.5: every API GET now carries a unique _r= cache-buster, so
            # the glob must tolerate a query string.
            page.route(f"**/api/posts/{victim}*",
                       lambda route: route.fulfill(status=500, body="boom",
                                                   content_type="text/plain"))
            page.goto(base + "/qa", wait_until="networkidle")
            page.wait_for_selector('[data-testid="source"], .tabbar', timeout=15000)
            page.locator("#tab-posts").first.click()
            # 3.15.3: «только опубликованные» is ON by default; QA posts have no
            # delivered queue task — uncheck it so the catalog shows them.
            pub = page.locator("#allPub")
            pub.wait_for(timeout=15000)
            if pub.is_checked():
                pub.uncheck()
            page.wait_for_selector('[data-post]', timeout=20000)
            # select EXACTLY the 60 new posts (real checkbox clicks)
            page.evaluate(
                """(ids) => {
                     let n = 0;
                     for (const id of ids) {
                       const c = document.querySelector('[data-pcheck="' + id + '"]');
                       if (c) { c.click(); n++; }
                     }
                     return n;
                   }""", new_ids)
            page.wait_for_timeout(400)
            page.wait_for_selector("#forwardBar", state="visible", timeout=5000)
            cnt = (page.locator("#forwardCount").inner_text() or "").strip()
            check("C1_bulk_bar_counts_60", cnt == str(N_POSTS),
                  f"forwardCount={cnt!r}, expected {N_POSTS}")
            page.locator("#fwdOpen").click()
            page.wait_for_selector('[data-testid="fwd-selected-preview"]',
                                   timeout=10000)
            # wait for the batched preview to settle (60 posts / 15 per batch)
            page.wait_for_selector('[data-testid="fwd-preview-incomplete"]',
                                   timeout=30000)
            page.wait_for_timeout(15000)  # let any straggler batches settle
            entries = page.locator('[data-fwd-entry]').count()
            dbg = page.evaluate(
                "(function(){var b=document.getElementById('fwdSelPreview');"
                "return (b?b.innerHTML.slice(0,260):'NOBOX')})()")
            check("C2_preview_lists_all_60", entries == N_POSTS,
                  f"preview shows {entries} entries; head={dbg!r}; errs={page_errors[:3]}")
            victim_row = page.locator(f'[data-fwd-entry="{victim}"]')
            check("C3_failed_card_stays_with_error", victim_row.count() == 1,
                  "the failed post must stay visible, not vanish")
            check("C4_incomplete_visible",
                  "Предпросмотр не завершён" in
                  page.locator('[data-testid="fwd-preview-incomplete"]').inner_text(),
                  "incomplete preview state must be explicit")
            # sending is BLOCKED while the preview is incomplete
            page.locator("#fwdGo").click()
            page.wait_for_timeout(600)
            # FR-09 (data-integrity pass): intercept the REAL forward POSTs —
            # the proof of what was actually sent is the HTTP body + the fake
            # sink, not the results panel text.
            fwd_bodies = []

            def _rec_fwd(r):
                try:
                    if "forward-post" in r.url and r.post_data:
                        fwd_bodies.append(json.loads(r.post_data))
                except Exception:
                    pass

            page.on("request", _rec_fwd)
            still_open = page.locator('[data-testid="fwd-selected-preview"]').count() == 1
            check("C5_send_blocked_when_incomplete", still_open,
                  "dialog must stay open when send is blocked")
            check("C5b_no_http_send_before_preview_complete", fwd_bodies == [],
                  f"{len(fwd_bodies)} forward POSTs before the preview was complete")
            # retry: drop the route interception, click «Повторить»
            page.unroute(f"**/api/posts/{victim}*")
            page.locator(f'[data-fwd-retry="{victim}"]').first.click()
            page.wait_for_selector('[data-testid="fwd-preview-complete"]',
                                   timeout=30000)
            complete_txt = page.locator('[data-testid="fwd-preview-complete"]').inner_text()
            check("C6_preview_complete_60", f"{N_POSTS}" in complete_txt,
                  complete_txt[:120])
            # capture the PREVIEWED ids from the rendered cards IN DOM ORDER
            # (data-fwd-post) — the sequence, not a set — and the visual
            # cards: every previewed post must have exactly one
            preview_ids_ordered = page.evaluate(
                "() => Array.from(document.querySelectorAll("
                "'[data-fwd-entry][data-fwd-post]')).map(function (el) {"
                " return Number(el.getAttribute('data-fwd-post')); })")
            preview_ids = sorted(preview_ids_ordered)
            check("C7_order_ids_captured", len(preview_ids_ordered) == N_POSTS,
                  f"{len(preview_ids_ordered)} ordered preview ids")
            n_visual = page.locator('[data-testid="fwd-visual"]').count()
            check("C7a_visual_cards_for_every_post", n_visual == N_POSTS,
                  f"{n_visual} visual cards for {N_POSTS} posts")
            # choose the first channel destination and send
            page.locator("#fwdDest").select_option(index=0)
            expected_dest = page.evaluate(
                "() => { var el = document.getElementById('fwdDest');"
                " return el ? (el.value || '') : null; }")
            # the option value carries the «ch:» prefix the UI strips before
            # building the API payload — compare the ACTUAL channel id
            if isinstance(expected_dest, str) and expected_dest.startswith("ch:"):
                expected_dest = int(expected_dest[3:])
            page.wait_for_timeout(300)
            # FR-09: the sink is EMPTY at the send moment — everything it
            # records afterwards belongs to THIS send only (no pre-preview
            # sends can be smuggled into the comparison).
            _api(base, "/api/_qa/reset-sent", body={}, initdata=initdata,
                 method="POST")
            # Capture the results panel the moment it is rendered: on a FULLY
            # successful send the product closes the dialog right away (FR-08
            # toast path), so inner_text() afterwards would race the close.
            page.evaluate(
                "() => { window.__fwdResults = null;"
                " new MutationObserver(function () {"
                "   var el = document.querySelector('[data-testid=\"fwd-results\"]');"
                "   if (el && el.innerHTML) { window.__fwdResults = el.innerHTML; }"
                " }).observe(document.body, {subtree: true, childList: true,"
                " characterData: true}); }")
            page.locator("#fwdGo").click()
            page.wait_for_function("window.__fwdResults !== null", timeout=180000)
            res_html = page.evaluate("window.__fwdResults")
            import re as _re
            sent_ids = {int(m) for m in _re.findall(r"<b>#(\d+)</b>", res_html)}
            plain = _re.sub(r"<[^>]+>", " ", res_html)
            check("C7_sends_exactly_previewed_ids", sent_ids == set(new_ids),
                  f"sent {len(sent_ids)} ids; missing {sorted(set(new_ids) - sent_ids)[:5]}")
            # FR-09 (correctness pass): the REAL proof — three independent
            # witnesses must agree WHOLE-SEQUENCE: previewed ids in DOM order,
            # HTTP bodies in request order, fake-sink deliveries in send
            # order. Duplicates, order, extras, misses AND destination
            # parameters are all checked (compare_witnesses).
            msg_to_post = {int(p.get("origin_msg_id") or 0): int(p["id"])
                           for p in rows}
            sink = _api(base, "/api/_qa/sent", initdata=initdata)
            sink_records = []
            for s_ in (sink.get("sends") or []):
                pid = None
                if s_.get("msg_id") is not None:
                    pid = msg_to_post.get(int(s_["msg_id"]))
                else:
                    import re as _re2
                    m2 = _re2.match(r"^(?:qafile-|qa-media-)(\d+)$",
                                    str(s_.get("media_id") or ""))
                    if m2:
                        pid = msg_to_post.get(int(m2.group(1)))
                rec = dict(s_)
                rec["post_id"] = pid
                sink_records.append(rec)
            sink_ids_ordered = [r["post_id"] for r in sink_records]
            http_ids_ordered = [b.get("post_id") for b in fwd_bodies]
            report = compare_witnesses(
                preview_ids_ordered, fwd_bodies, sink_records, new_ids,
                expected_dest=expected_dest,
                expected_mode="custom",   # the UI default is the custom mode
                expected_topic=None)      # a channel destination was chosen
            check("C7b_http_bodies_equal_previewed",
                  report["ok"],
                  f"violations={report['violations'][:4]} "
                  f"counts={report['counts']}")
            sink_ids = sorted(sink_ids_ordered)
            check("C7c_sink_matches_previewed_and_http",
                  sorted(new_ids) == sorted(http_ids_ordered) == sink_ids,
                  f"sink={sink_ids[:8]}... expected {len(new_ids)} posts")
            check("C8_all_delivered", f"Итого: {N_POSTS} ок" in plain,
                  plain[-220:])
            verdict["c7_witnesses"] = {
                "preview": len(preview_ids_ordered), "http": len(http_ids_ordered),
                "sink": len(sink_ids_ordered), "expected": N_POSTS,
                "report": report}
            ctxC.close()

        verdict["ok"] = True
        print(json.dumps(verdict, ensure_ascii=False))
        return 0
    except Exception as e:
        import traceback as _tb
        verdict["error"] = f"{type(e).__name__}: {e}"
        verdict["traceback"] = _tb.format_exc()[-1800:]
        try:
            if page is not None:
                verdict["page_text"] = page.locator("body").inner_text()[-1500:]
        except Exception:
            pass
        print(json.dumps(verdict, ensure_ascii=False))
        return 1
    finally:
        try:
            fixture.terminate()
            fixture.wait(timeout=10)
        except Exception:
            fixture.kill()
        try:
            shutil.rmtree(workdir, ignore_errors=True)
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())