"""Post-level functional audit (real browser) for mymp4 3.9.0 closeout.

Exercises the most user-critical post flow that the render-sweep does not cover:
post cards render -> open the per-post action menu -> open the full preview
(#previewModal) -> verify it has real content. Runs against the fixture backend
(tests/e2e/fixture_app.py, route /qa injects a valid owner initData).

    python tests/e2e/functional_audit_posts.py --base http://127.0.0.1:8200
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright  # noqa: E402
from visual_qa import Rec, open_page, settle  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8200")
    ap.add_argument("--out", default="qa-artifacts/390-audit")
    args = ap.parse_args()
    rec = Rec(args.out)
    results = []

    def check(name, ok, detail=None):
        results.append({"name": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + ("  " + str(detail) if detail is not None else ""))

    with sync_playwright() as pw:
        br, ctx, page = open_page(pw, rec, 390, 844, "light")
        try:
            page.goto(args.base + "/qa", wait_until="domcontentloaded")
            settle(page)

            page.click("#tabnav button[data-tab='posts']")
            page.wait_for_timeout(700)
            cards = page.locator(".postcard").count()
            check("posts tab: cards render", cards >= 1, cards)
            rec.shot(page, "390x844-flow", "light", "posts-list")

            if cards:
                # per-post action menu on the first card
                page.locator(".postcard [data-pmenu]").first.click()
                page.wait_for_timeout(250)
                n_preview = page.locator("[data-act='preview']").count()
                check("post menu: 'Просмотр' action present", n_preview >= 1, n_preview)
                # open full preview
                page.locator("[data-act='preview']").first.click()
                page.wait_for_timeout(500)
                opened = page.locator("#previewModal").evaluate(
                    "el => el ? el.classList.contains('open') : false")
                content = page.locator("#previewSheet").evaluate(
                    "el => el ? el.textContent.trim().length : 0")
                check("preview modal opens", opened, opened)
                check("preview modal has real content", content > 10, content)
                rec.shot(page, "390x844-flow", "light", "posts-preview")
        finally:
            ctx.close()
            br.close()

    failed = [r for r in results if not r["ok"]]
    report = {"checks": len(results), "failed": len(failed), "results": results,
              "console": rec.console}
    (Path(args.out) / "posts-audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("posts-audit checks %d failed %d console %d" %
          (len(results), len(failed), len(rec.console)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
