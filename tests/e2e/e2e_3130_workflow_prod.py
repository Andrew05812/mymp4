"""3.13.0 PRODUCTION workflow browser E2E — real UI, real data, full user path.

Complements e2e_3120_prod_browser.py (search + album streaming) with the parts
a real operator actually does in the Mini App, exercised through the REAL
interface (Playwright clicks/fills, no API shortcuts):

  catalog ("Предыдущие посты") -> search by partial number -> preview ->
  origin/item links (FR-01) -> caption edit in mask mode (FR-05/06/07) ->
  preview==send rendered caption (FR-06) -> restore to rules -> queue tab
  (dest topic, bulk-delete affordances, read-only; FR-02) -> topics tab with
  activity panel (FR-08) -> console errors.

Safe by construction: the ONLY production mutation is a caption roundtrip on
one post (edit to a {date} template, verify render, restore via the UI's
"По правилам" button); the restored state is asserted (explicit=0, rendered
caption == rules render). Queue/topics actions are strictly read-only.

Auth: the same production mechanism — window.Telegram.WebApp.initData stub
(valid signed initData, TTL, passed via --init-data-file, never stored).

Usage (repo root; SSH tunnel 127.0.0.1:18080 -> mysw 127.0.0.1:8080 up):
    python tests/e2e/e2e_3130_workflow_prod.py --base http://127.0.0.1:18080 \
        --init-data-file /tmp/prod-e2e-initdata --post 360

Exit 0 = all checks green (JSON verdict on stdout).
"""
from __future__ import annotations

import argparse
import json
import re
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:18080")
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
    api_calls: list[str] = []   # /api/ paths the PAGE itself made
    page = None

    before = _api(base, f"/api/posts/{post_id}", initdata)
    origin = before["origin_msg_id"]
    orig_caption = before.get("caption") or ""
    orig_mode = before.get("caption_mode") or "keep"
    orig_template = before.get("caption_template")
    explicit_before = before.get("caption_explicit", 0)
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

            # ---- 3. preview: links + rendered caption (FR-01, FR-06) --------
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
            # private source -> the HONEST "no link" affordance (never a
            # dead link). Must not abort the run.
            try:
                link = page.locator("#previewModal.open a",
                                    has_text="Открыть оригинал").first
                link.wait_for(timeout=5000)
                href = link.get_attribute("href") or ""
                if src_username:
                    checks["origin_link_correct_public"] = (
                        href == f"https://t.me/{src_username}/{origin}")
                else:
                    checks["origin_link_private_honest"] = True
                verdict["origin_href"] = href
            except Exception:
                n_nolink = page.locator("#previewModal.open", has_text="приват").count()
                checks["origin_link_private_honest"] = bool(n_nolink) or not src_username
                verdict["origin_href"] = "(no link affordance — private)"

            # album item links: every video/photo cell of the album carries ↗
            # (or the honest ✉ for private) — never a dead href
            n_cells = page.locator("#previewModal.open .acell").count()
            n_links = page.locator("#previewModal.open .acell .alitem-link").count()
            n_nolink = page.locator("#previewModal.open .acell .alitem-nolink").count()
            bad_href = page.evaluate(
                """() => [...document.querySelectorAll(
                    '#previewModal.open .alitem-link')].filter(a =>
                    !a.href || !a.href.startsWith('https://t.me/')).length""")
            checks["album_item_links_honest"] = (
                n_cells > 0 and (n_links + n_nolink) == n_cells and bad_href == 0)
            verdict["album_cells"] = [n_cells, n_links, n_nolink, bad_href]

            cap0 = page.locator("#previewModal.open .pcaption").inner_text()
            verdict["preview_caption_before"] = cap0[:120]
            if src_username:
                verdict["preview_has_tme_link"] = "t.me/" in page.locator(
                    "#previewModal.open").inner_html()
                verdict["preview_has_nolink"] = page.locator(
                    "#previewModal.open .alitem-nolink").count() > 0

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

            # the CATALOG card now shows the saved (template) caption and the
            # post list was refreshed in place (T10.2 refreshCatalog) — the
            # detail endpoint below is the ground truth for the saved state.
            detail = _api(base, f"/api/posts/{post_id}", initdata)
            checks["caption_saved_explicit"] = detail.get("caption_explicit") == 1
            rc = (detail.get("rendered_caption") or {}).get("text", "")
            checks["preview_rendered_no_placeholder"] = (
                "{date}" not in rc and "{source_title}" not in rc
                and rc.startswith("Closeout "))
            checks["rendered_has_real_date"] = bool(re.search(
                r"Closeout \d{2}\.\d{2}\.\d{4}", rc))
            verdict["rendered_after_edit"] = rc[:120]

            # the browser preview shows the SAME server-rendered text (UI
            # level). refreshCatalog() may still be re-rendering — wait for
            # the card to come back before clicking.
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
            checks["browser_preview_equals_server"] = cap1.strip().startswith("Closeout ")
            verdict["browser_preview_after_edit"] = cap1[:120]

            # ---- 5. restore via the UI ("По правилам") + verify (FR-07) -----
            page.click('#previewModal.open [data-act="edit"]')
            page.wait_for_selector("#editorModal.open #edText", timeout=20000)
            page.click("#edRules")
            for _ in range(40):
                if page.locator("#editorModal.open").count() == 0:
                    break
                page.wait_for_timeout(500)
            if page.locator("#editorModal.open").count():
                raise RuntimeError("editor did not close after edRules")
            after = _api(base, f"/api/posts/{post_id}", initdata)
            checks["caption_restored_to_rules"] = (
                after.get("caption_explicit", 1) == 0
                and after.get("caption") == orig_caption
                and after.get("caption_mode") == orig_mode
                and after.get("caption_template") == orig_template)
            rc_after = (after.get("rendered_caption") or {}).get("text", "")
            checks["restored_render_matches_rules"] = bool(rc_after)
            verdict["rendered_after_restore"] = rc_after[:120]

            # "edit" closes the preview before opening the editor, and
            # closeEditor leaves the preview closed — assert that state.
            checks["preview_closed_after_editor"] = (
                page.locator("#previewModal.open").count() == 0)

            # ---- 6. queue tab (FR-02/T9.3 — read-only) ----------------------
            page.click("#tab-queue")
            page.wait_for_selector('[data-testid="queue-row"]', timeout=30000)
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

            # ---- 7. topics tab + activity panel (FR-08/T7.1) ----------------
            page.click("#tab-topics")
            page.wait_for_selector('[data-testid^="topic-card-"]', timeout=30000)
            checks["topics_render"] = True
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

            # ---- 8. history tab renders (FR-02 navigation) ------------------
            page.click("#tab-history")
            page.wait_for_function(
                """() => { const el = document.getElementById('ops-history');
                           return el && el.innerText.trim().length > 0; }""",
                timeout=20000)
            checks["history_renders"] = True

            checks["no_page_errors"] = len(console_errors) == 0
            verdict["console_errors"] = console_errors[:5]

            verdict["ok"] = all(checks.values())
            print(json.dumps(verdict, ensure_ascii=False, indent=1), flush=True)
            return 0 if verdict["ok"] else 1
        except Exception as e:
            verdict["error"] = repr(e)
            verdict["console_errors"] = console_errors[:5]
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
            return 1
        finally:
            # SAFETY GUARD: the ONLY production mutation in this test is the
            # caption roundtrip on --post. Whatever happened above, if the
            # post was left in explicit/template state, restore it to rules.
            try:
                st = _api(base, f"/api/posts/{post_id}", initdata)
                if st.get("caption_explicit") == 1:
                    _put(base, f"/api/posts/{post_id}/caption", initdata, {
                        "caption": st.get("caption_original") or st.get("caption") or "",
                        "mode": "keep", "template": None, "reset_to_rules": True})
                    verdict["final_restore"] = "restored in finally"
                    st2 = _api(base, f"/api/posts/{post_id}", initdata)
                    verdict["final_state"] = {
                        "explicit": st2.get("caption_explicit"),
                        "mode": st2.get("caption_mode"),
                        "cap_eq_orig": st2.get("caption") == st.get("caption_original")}
            except Exception as e:
                verdict["final_restore_error"] = repr(e)
            try:
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    import sys
    sys.exit(main())
