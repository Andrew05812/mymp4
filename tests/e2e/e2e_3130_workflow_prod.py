"""3.13.1 PRODUCTION workflow browser E2E — real UI, real data, full user path.

Complements e2e_3120_prod_browser.py (search + album streaming) with the parts
a real operator actually does in the Mini App, exercised through the REAL
interface (Playwright clicks/fills, no API shortcuts for UI claims).

Audit-hardened version (3.13.1 post-hotfix audit, 14.12):
  - browser caption is compared to the server rendered_caption with EXACT
    (stripped) equality — never a prefix check;
  - the restore is verified against the PRE-EDIT server render (exact or
    whitespace-normalized, which one passed is recorded);
  - the private-source fallback is verified as the EXACT honest UI text
    ("Оригинал: приватный — только в приложении") and the ABSENCE of the
    "Открыть оригинал" link — not merely "source has no username";
  - every album cell link is compared 1:1 with the server-computed
    item_links[i] (href == url, or the honest no-link with the API reason);
  - bulk selection is exercised for real: checking a box SHOWS the
    "Удалить выбранные (1)" button, unchecking HIDES it (pure UI state —
    no delete is ever sent);
  - the History tab check captures the /api/events HTTP STATUS (must be 200)
    and verifies the legacy-row contract in the rendered UI: rows with a
    resolved post get the "Открыть пост #N" button, legacy rows (no post)
    get none — matching the API split on the same page;
  - the finally-guard restore failing now forces a NON-ZERO exit code.

Safe by construction: the ONLY production mutation is a caption roundtrip on
one post (edit to a {date} template, verify render, restore via the UI's
"По правилам" button); the finally-guard restores state on ANY crash path.

Auth: the same production mechanism — window.Telegram.WebApp.initData stub
(valid signed initData, TTL, passed via --init-data-file, never stored).

Usage (repo root; SSH tunnel 127.0.0.1:18091 -> mysw 127.0.0.1:8080 up):
    python tests/e2e/e2e_3130_workflow_prod.py --base http://127.0.0.1:18091 \
        --init-data-file /tmp/prod-e2e-initdata --post 360

Exit 0 = all checks green AND the post left clean (JSON verdict on stdout).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path


def _api(base: str, path: str, initdata: str):
    req = urllib.request.Request(base + path, headers={"X-Init-Data": initdata})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def _put(base: str, path: str, initdata: str, body: dict):
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        base + path, data=data, method="PUT",
        headers={"Content-Type": "application/json", "X-Init-Data": initdata})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


PRIVATE_FALLBACK_TEXT = "Оригинал: приватный — только в приложении"


def main() -> int:
    # the harness console is cp1251; the UI contains ✗/✓ — never crash the
    # verdict print on encoding
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:18091")
    ap.add_argument("--init-data-file", required=True)
    ap.add_argument("--post", type=int, default=360,
                    help="production post id used for the caption roundtrip (album 58837)")
    args = ap.parse_args()

    initdata = Path(args.init_data_file).read_text(encoding="utf-8").strip()
    base = args.base.rstrip("/")
    post_id = args.post

    checks: dict = {}
    verdict: dict = {"ok": False, "checks": checks, "base": base}
    console_errors: list[str] = []
    api_calls: list[str] = []       # /api/ paths the PAGE itself made
    events_status: list[int] = []   # HTTP statuses of /api/events responses
    caption_puts: list[dict] = []   # PUT /caption: status + body (diagnostics)
    page = None
    rc = 1

    before = _api(base, f"/api/posts/{post_id}", initdata)
    origin = before["origin_msg_id"]
    orig_caption = before.get("caption") or ""
    orig_mode = before.get("caption_mode") or "keep"
    orig_template = before.get("caption_template")
    explicit_before = before.get("caption_explicit", 0)
    before_rc = (before.get("rendered_caption") or {}).get("text", "")
    src_username = (before.get("source") or {}).get("username")
    print(f"[workflow] post={post_id} origin={origin} source={src_username} "
          f"explicit_before={explicit_before}", flush=True)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True,
                                     args=["--autoplay-policy=no-user-gesture-required"])
        ctx = browser.new_context(viewport={"width": 390, "height": 840},
                                  locale="ru-RU")
        ctx.route("**/telegram-web-app.js", lambda route: route.abort())
        ctx.add_init_script(
            "window.Telegram = { WebApp: { initData: %s, "
            "openTelegramLink: function(){}, ready: function(){}, "
            "expand: function(){}, initDataUnsafe: {} } };" % json.dumps(initdata))
        page = ctx.new_page()
        page.on("pageerror", lambda e: console_errors.append(str(e)))
        page.on("request", lambda r: api_calls.append(r.url) if "/api/" in r.url else None)
        page.on("response", lambda r: events_status.append(r.status)
                if "/api/events" in r.url else None)
        page.on("response", lambda r: _capture_put(r))

        def _capture_put(r) -> None:
            if r.request.method == "PUT" and "/caption" in r.url:
                try:
                    body = r.text()[:300]
                except Exception:
                    body = "(unavailable)"
                caption_puts.append({"status": r.status, "body": body})

        def toasts() -> list:
            return page.evaluate(
                """() => [...document.querySelectorAll('.toast, [class*=toast]')]
                    .map(e => e.textContent)""")

        def open_tab(tab_id: str, ready_sel: str, tries: int = 3) -> None:
            """Click a tab and wait for its content. A blip in the SSH tunnel
            (the same tunnel streams 13MB videos) makes a pane show the honest
            'Не удалось загрузить' state with a real 'Повторить' button —
            retry through THAT button instead of failing the run."""
            for i in range(tries):
                # 3.15.3: второстепенные вкладки живут в меню «Ещё».
                if tab_id in ("#tab-monitor", "#tab-rules", "#tab-topics",
                              "#tab-backup", "#tab-accounts", "#tab-access"):
                    page.click("#tab-more")
                page.click(tab_id)
                try:
                    page.wait_for_selector(ready_sel, timeout=30000)
                    return
                except Exception:
                    if i == tries - 1:
                        raise
                    verdict.setdefault("tab_retries", {})[tab_id] = \
                        verdict.get("tab_retries", {}).get(tab_id, 0) + 1
                    btn = page.locator('[data-oprefresh]')
                    if btn.count():
                        btn.first.click()          # the pane's own retry
                        page.wait_for_timeout(3000)
                    else:
                        page.wait_for_timeout(2000)

        def search(q: str, timeout_s: float = 25.0) -> list:
            qenc = urllib.parse.quote(q, safe='')
            before = cards()
            n = len(api_calls)
            page.fill("#allQ", q)
            deadline = time.time() + timeout_s
            found = False
            while time.time() < deadline:
                if any(f"/api/posts?" in u and f"q={qenc}" in u for u in api_calls[n:]):
                    found = True
                    break
                page.wait_for_timeout(150)
            if not found:
                verdict["search_timeout_q"] = q
            # wait for the render: the «Загрузка…» placeholder must be gone
            # and the card list must be stable across two samples (the first
            # empty sample is the loading placeholder, not a result)
            prev = None
            for _ in range(80):
                page.wait_for_timeout(300)
                loading = page.locator("#allList", has_text="Загрузка").count() > 0
                cur = cards()
                if not loading and cur == prev and (prev is not None):
                    if prev == [] and not found:
                        pass  # still waiting for the response to land
                    else:
                        return cur
                prev = cur
            got = prev or []
            if qenc and not any(str(post_id) in str(c) for c in got):
                verdict.setdefault("search_debug", {})[q] = {
                    "api_calls_since": [u.split("/api/posts?", 1)[-1][:80]
                                        for u in api_calls[n:][:5]],
                    "cards": got[:10], "n_cards": len(got)}
            return got

        def cards() -> list:
            return [el.get_attribute("data-post")
                    for el in page.locator("#allList .postcard").all()]

        try:
            # ---- 1. app + catalog (FR-09) -----------------------------------
            page.goto(base + "/", wait_until="domcontentloaded")
            page.wait_for_selector("#tab-posts", timeout=25000)
            page.click("#tab-posts")
            page.wait_for_selector("#allQ", state="visible", timeout=30000)
            page.wait_for_selector("#allList .postcard", timeout=30000)
            checks["catalog_renders_real_posts"] = len(cards()) > 0
            verdict["catalog_first_page"] = len(cards())
            verdict["post_in_first_page"] = str(post_id) in cards()

            # ---- 2. search: partial number finds the target (FR-09/3.12) ----
            partial = str(origin)[-4:]
            found = search(partial)
            checks["search_partial_number_finds_post"] = str(post_id) in found

            target = f'.postcard[data-post="{post_id}"]'

            def scroll_to_post():
                """Page the catalog down via the real «Загрузить ещё» button
                until the target card is in the DOM (safe, read-only)."""
                for _ in range(25):
                    if page.locator(target).count():
                        return True
                    more = page.locator("#allMore")
                    if more.count() == 0 or more.evaluate("el => el.style.display === 'none'"):
                        return False
                    before_n = len(cards())
                    more.click()
                    try:
                        page.wait_for_function(
                            f"""() => document.querySelectorAll('#allList .postcard').length > {before_n}""",
                            timeout=15000)
                    except Exception:
                        page.wait_for_timeout(1000)
                return page.locator(target).count() > 0

            # ---- 3. preview: links + rendered caption (FR-01, FR-06) --------
            if str(post_id) in found:
                page.click(target)
            else:
                # catalog shows 100 most recent; post 360 is deep -> clear the
                # filter and page down via the real «Ещё» button
                page.fill("#allQ", "")
                page.wait_for_timeout(2000)
                if not scroll_to_post():
                    verdict["scroll_debug"] = {
                        "cards": len(cards()), "more_visible":
                        bool(page.locator("#allMore").count()) and
                        page.locator("#allMore").evaluate("el => el.style.display !== 'none'")}
                    raise RuntimeError("target post not found in catalog by paging")
                page.click(target)
            page.wait_for_selector("#previewModal.open .pcaption", timeout=25000)

            # origin link: public source -> exact t.me/<u>/<msg> URL;
            # private source -> the EXACT honest fallback text and NO link.
            detail = _api(base, f"/api/posts/{post_id}", initdata)
            api_link = detail.get("link") or {}
            api_item_links = detail.get("item_links") or []
            n_origin_links = page.locator(
                "#previewModal.open a", has_text="Открыть оригинал").count()
            if api_link.get("url"):
                href = page.locator(
                    "#previewModal.open a", has_text="Открыть оригинал").first.get_attribute("href") or ""
                checks["origin_link_matches_api"] = (href == api_link["url"])
                verdict["origin_href"] = href
            else:
                modal_text = page.locator("#previewModal.open").inner_text()
                checks["origin_private_honest_fallback"] = (
                    n_origin_links == 0
                    and PRIVATE_FALLBACK_TEXT in modal_text)
                verdict["origin_href"] = "(no link; api reason: %s)" % api_link.get("reason")
            verdict["origin_link_api"] = api_link

            # album item links: every cell must match the server-computed
            # item_links[i] 1:1 — href == url, or the honest no-link with the
            # API reason in the title (never a dead/foreign href).
            cells = page.evaluate(
                """() => [...document.querySelectorAll('#previewModal.open .acell')].map(c => {
                    const a = c.querySelector('.alitem-link');
                    if (a) return {kind: 'link', href: a.href || null};
                    const s = c.querySelector('.alitem-nolink');
                    return {kind: 'nolink', reason: s ? (s.title || '') : null};
                })""")
            # 3.14.3: a NON-album target legitimately has 0 album cells;
            # the API still returns one honest self item_links entry for the
            # origin fallback. The 1:1 cell comparison applies to real
            # albums only (grouped posts / >1 item links).
            is_album = bool(detail.get("grouped_id")) or len(api_item_links) > 1
            if is_album and len(cells) != len(api_item_links):
                checks["album_item_links_match_api"] = False
                verdict["album_mismatch"] = "count %d vs %d" % (len(cells), len(api_item_links))
            elif not is_album:
                checks["album_item_links_match_api"] = len(cells) == 0
                verdict["album_note"] = "non-album target (vacuous, 0 cells expected)"
            else:
                bad = []
                for i, (cell, il) in enumerate(zip(cells, api_item_links)):
                    if il.get("url"):
                        if cell["kind"] != "link" or cell["href"] != il["url"]:
                            bad.append([i, "expected link " + str(il["url"]), cell])
                    else:
                        if cell["kind"] != "nolink" or (il.get("reason") and cell["reason"] != il.get("reason")):
                            bad.append([i, "expected nolink " + str(il.get("reason")), cell])
                # 3.14.3: a NON-album target (0 cells, 0 item_links) is a
                # vacuous pass, not a failure -- prod posts moved from the
                # 3.14.2 album fixture (post 360) to single videos (664).
                # Real albums (item_links > 0) stay strictly 1:1 and > 0.
                checks["album_item_links_match_api"] = (
                    not bad and (len(cells) > 0 or not api_item_links))
                verdict["album_mismatch"] = bad[:3]
                if not cells and not api_item_links:
                    verdict["album_note"] = "target is not an album (vacuous)"
            verdict["album_cells"] = len(cells)

            cap0 = page.locator("#previewModal.open .pcaption").inner_text()
            verdict["preview_caption_before"] = cap0[:120]

            # ---- 4. caption edit: MASK mode, preview==send (FR-05/06/07) ----
            page.click('#previewModal.open [data-act="edit"]')
            for _ in range(40):
                if page.locator("#editorModal.open #edText").count():
                    break
                page.wait_for_timeout(500)
            if not page.locator("#editorModal.open #edText").count():
                verdict["editor_debug"] = {
                    "toasts": page.evaluate(
                        """() => [...document.querySelectorAll('.toast, [class*=toast]')]
                            .map(e => e.textContent)"""),
                    "last_api": api_calls[-10:],
                    "sheet_len": page.evaluate(
                        "() => (document.getElementById('editorSheet')||{}).innerHTML?.length || 0"),
                }
                raise RuntimeError("editor did not open")
            page.click('#editorModal.open [data-mode="tpl"]')   # "Маска"
            page.fill("#edText", "Closeout {date}: {source_title}")
            page.wait_for_function(
                """() => { const p = document.getElementById('edPreview');
                           return p && /Closeout \\d{2}\\.\\d{2}\\.\\d{4}/.test(p.textContent); }""",
                timeout=15000)
            checks["editor_live_preview_renders_date"] = True
            page.click("#edSave")
            page.wait_for_selector("#editorModal.open", state="detached", timeout=20000)

            # ground truth for the saved state + the server render
            detail = _api(base, f"/api/posts/{post_id}", initdata)
            checks["caption_saved_explicit"] = detail.get("caption_explicit") == 1
            rc = (detail.get("rendered_caption") or {}).get("text", "")
            checks["preview_rendered_no_placeholder"] = (
                "{date}" not in rc and "{source_title}" not in rc
                and rc.startswith("Closeout "))
            checks["rendered_has_real_date"] = bool(re.search(
                r"Closeout \d{2}\.\d{2}\.\d{4}", rc))
            verdict["rendered_after_edit"] = rc[:120]

            # the browser preview must show the SAME server-rendered text —
            # EXACT (stripped) equality, not a prefix.
            for _ in range(40):
                if page.locator(f'.postcard[data-post="{post_id}"]').count():
                    break
                page.wait_for_timeout(300)
            if not page.locator(f'.postcard[data-post="{post_id}"]').count():
                verdict["reopen_debug"] = {"cards": len(cards())}
                page.fill("#allQ", "")
                page.wait_for_timeout(2000)
                scroll_to_post()
            page.click(f'.postcard[data-post="{post_id}"]')
            page.wait_for_selector("#previewModal.open .pcaption", timeout=25000)
            cap1 = page.locator("#previewModal.open .pcaption").inner_text()
            exact = cap1.strip() == rc.strip()
            checks["browser_preview_equals_server_exact"] = exact
            verdict["browser_preview_after_edit"] = cap1[:120]
            if not exact:
                verdict["preview_diff"] = {
                    "exact": False, "norm_equal": _norm(cap1) == _norm(rc),
                    "browser": _norm(cap1)[:200], "server": _norm(rc)[:200]}

            # ---- 5. restore via the UI ("По правилам") + verify (FR-07) -----
            # the SSH tunnel behind this E2E can blip for a second; a detail
            # fetch that fails during such a blip shows an honest error toast
            # and the editor simply does not open. Retry once with
            # diagnostics before calling it a defect.
            for attempt in (1, 2):
                page.click('#previewModal.open [data-act="edit"]')
                try:
                    page.wait_for_selector("#editorModal.open #edText", timeout=20000)
                    break
                except Exception:
                    if attempt == 2:
                        verdict["edopen_debug"] = {
                            "toasts": toasts()[:5],
                            "last_api": api_calls[-10:]}
                        raise
                    verdict["edopen_retry"] = {
                        "attempt": attempt,
                        "toasts": toasts()[:5],
                        "last_api": api_calls[-10:]}
                    # let any error toast settle and reopen the preview if
                    # the failed attempt closed it
                    page.wait_for_timeout(1500)
                    if page.locator("#previewModal.open").count() == 0:
                        page.click(f'.postcard[data-post="{post_id}"]')
                        page.wait_for_selector(
                            "#previewModal.open .pcaption", timeout=25000)
            puts_before = len(caption_puts)
            page.click("#edRules")
            # the UI closes the editor ONLY after the reset PUT resolves; a
            # failed PUT leaves it open with an error toast — capture WHY.
            for _ in range(40):
                if page.locator("#editorModal.open").count() == 0:
                    break
                page.wait_for_timeout(500)
            if page.locator("#editorModal.open").count():
                verdict["edrules_debug"] = {
                    "puts": caption_puts[puts_before:],
                    "toasts": toasts()[:5]}
                raise RuntimeError(
                    "editor did not close after edRules — PUT failed/hung "
                    "(see edrules_debug)")
            after = _api(base, f"/api/posts/{post_id}", initdata)
            checks["caption_restored_to_rules"] = (
                after.get("caption_explicit", 1) == 0
                and after.get("caption") == orig_caption
                and after.get("caption_mode") == orig_mode
                and after.get("caption_template") == orig_template)
            rc_after = (after.get("rendered_caption") or {}).get("text", "")
            exact_r = rc_after.strip() == before_rc.strip()
            norm_r = _norm(rc_after) == _norm(before_rc)
            checks["restored_render_equals_before_edit"] = bool(before_rc) and (exact_r or norm_r)
            verdict["restore_render_compare"] = {
                "exact": exact_r, "whitespace_normalized": norm_r,
                "before": before_rc[:100], "after": rc_after[:100]}

            # "edit" closes the preview before opening the editor, and
            # closeEditor leaves the preview closed — assert that state.
            checks["preview_closed_after_editor"] = (
                page.locator("#previewModal.open").count() == 0)

            # ---- 6. queue tab (FR-02/T9.3 — read-only) ----------------------
            open_tab("#tab-queue", '[data-testid="queue-row"]')
            n_rows = page.locator('[data-testid="queue-row"]').count()
            checks["queue_rows_render"] = n_rows > 0
            # every deletable row offers a bulk-select checkbox; no delete is
            # CLICKED (production data safety)
            n_checks = page.locator('#ops-queue [data-qsel]').count()
            n_delbtns = page.locator('#ops-queue [data-del]').count()
            checks["queue_bulk_delete_affordance"] = n_checks > 0 and n_checks == n_delbtns
            # safe-state contract (queue.DELETE_SAFE / DELETE_RISKY):
            #  - processing/sending rows must NOT show a direct delete;
            #  - every other row (incl. succeeded — soft delete, history is
            #    preserved; delivery_unknown — server force-confirm path)
            #    shows the button.
            del_states = page.evaluate(
                """() => [...document.querySelectorAll('#ops-queue .qrow')].map(r =>
                    [(r.querySelector('.pill')?.title || ''),
                     !!r.querySelector('[data-del]')])""")
            bad_states = [(s, has) for s, has in del_states
                          if (s in ('processing', 'sending') and has)
                          or (s not in ('processing', 'sending') and not has)]
            checks["queue_delete_states_match_contract"] = (
                len(del_states) > 0 and not bad_states)
            verdict["queue_del_states_bad"] = bad_states[:5]
            verdict["queue_rows"] = [n_rows, n_checks, n_delbtns]
            # destination topic links, if routing produced them (T9.3)
            n_qtopic = page.locator('#ops-queue .qtopic').count()
            verdict["queue_dest_topic_links"] = n_qtopic
            # REAL bulk-selection state change (pure UI, no delete sent):
            # check a box -> the bulk button appears with the count;
            # uncheck -> it hides again.
            first_box = page.locator('#ops-queue [data-qsel]').first
            bulk = page.locator('#ops-queue [data-qbulkdel]')
            hidden_before = bulk.evaluate("el => el.style.display === 'none'")
            first_box.check()
            shown_after = bulk.evaluate("el => el.style.display !== 'none'")
            bulk_label = bulk.text_content() or ""
            first_box.uncheck()
            hidden_again = bulk.evaluate("el => el.style.display === 'none'")
            checks["queue_bulk_selection_toggles"] = (
                hidden_before and shown_after and "(1)" in bulk_label and hidden_again)
            verdict["queue_bulk_toggle"] = [hidden_before, shown_after,
                                            bulk_label, hidden_again]

            # ---- 7. topics tab + activity panel (FR-08/T7.1) ----------------
            open_tab("#tab-topics", '[data-testid^="topic-card-"]')
            checks["topics_render"] = True
            # the routing mode is surfaced in the UI (prod runs legacy — the
            # honest label, not a silent claim of topics routing)
            mode_text = page.locator("#ops-topics").inner_text()
            verdict["topics_mode_label_shows_legacy"] = "legacy" in mode_text
            # open the first topic's preview -> activity panel appears
            page.click('[data-testid^="topic-card-"] [data-topics-preview]')
            page.wait_for_selector('[data-testid="topic-activity"]', timeout=15000)
            # wait for the REAL activity data (replaces the loading placeholder)
            page.wait_for_function(
                """() => { const el = document.querySelector('[data-testid="topic-activity"]');
                           return el && /Доставлено:/.test(el.textContent); }""",
                timeout=15000)
            act_text = page.locator('[data-testid="topic-activity"]').inner_text()
            checks["topic_activity_panel"] = "Доставлено:" in act_text
            verdict["topic_activity"] = act_text[:120]

            # ---- 8. history tab (FR-02 navigation, incl. legacy rows) ------
            open_tab("#tab-history", '[data-testid="history-row"]')
            h_rows = page.locator('[data-testid="history-row"]').count()
            gopost_rows = page.evaluate(
                """() => [...document.querySelectorAll(
                    '[data-testid="history-row"] [data-gopost]')]
                    .map(b => b.getAttribute('data-gopost'))""")
            legacy_rows = h_rows - len(gopost_rows)
            checks["history_api_200"] = bool(events_status) and all(
                s == 200 for s in events_status)
            checks["history_rows_render"] = h_rows > 0
            # legacy contract in the rendered UI: resolved rows have the
            # button with a numeric post id; legacy rows simply have none
            # (never a broken/empty link)
            checks["history_legacy_contract"] = (
                len(gopost_rows) > 0 and legacy_rows > 0
                and all(re.fullmatch(r"\d+", g) for g in gopost_rows))
            verdict["history"] = {"rows": h_rows, "with_post": len(gopost_rows),
                                  "legacy_no_post": legacy_rows,
                                  "api_statuses": events_status[:5]}

            checks["no_page_errors"] = len(console_errors) == 0
            verdict["console_errors"] = console_errors[:5]
            # every caption mutation the page made must have been accepted
            checks["caption_puts_all_200"] = bool(caption_puts) and all(
                p["status"] == 200 for p in caption_puts)
            verdict["caption_puts"] = caption_puts

            verdict["ok"] = all(checks.values())
            rc = 0 if verdict["ok"] else 1
            print(json.dumps(verdict, ensure_ascii=False, indent=1), flush=True)
        except Exception as e:
            verdict["error"] = repr(e)
            verdict["console_errors"] = console_errors[:5]
            rc = 1
            try:
                page.screenshot(path="/tmp/workflow_fail.png")
                verdict["screenshot"] = "/tmp/workflow_fail.png"
            except Exception:
                pass
            try:
                verdict["modal_html"] = page.locator("#previewModal").inner_html()[:1200]
            except Exception:
                pass
            print(json.dumps(verdict, ensure_ascii=False, indent=1), flush=True)
        finally:
            # SAFETY GUARD: the ONLY production mutation in this test is the
            # caption roundtrip on --post. Whatever happened above, if the
            # post was left in explicit/template state, restore it to rules.
            # A failed restore (or a post still not clean) fails the run.
            try:
                st = _api(base, f"/api/posts/{post_id}", initdata)
                if st.get("caption_explicit") == 1:
                    _put(base, f"/api/posts/{post_id}/caption", initdata, {
                        "caption": st.get("caption_original") or st.get("caption") or "",
                        "mode": "keep", "template": None, "reset_to_rules": True})
                    verdict["final_restore"] = "restored in finally"
                st2 = _api(base, f"/api/posts/{post_id}", initdata)
                clean = (st2.get("caption_explicit") == 0
                         and st2.get("caption") == st2.get("caption_original")
                         and st2.get("caption_template") is None)
                verdict["final_state"] = {
                    "explicit": st2.get("caption_explicit"),
                    "mode": st2.get("caption_mode"),
                    "cap_eq_orig": st2.get("caption") == st2.get("caption_original"),
                    "clean": clean}
                if not clean:
                    rc = 1
                    verdict["final_state_error"] = "post left NOT clean"
            except Exception as e:
                rc = 1
                verdict["final_restore_error"] = repr(e)
            try:
                browser.close()
            except Exception:
                pass
    return rc


if __name__ == "__main__":
    import sys
    sys.exit(main())
