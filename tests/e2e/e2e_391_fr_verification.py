"""3.9.0 FR verification E2E (in-process ASGI, fixture app, real endpoints).

Exercises the FR functional flows that are verifiable WITHOUT live Telegram
delivery: preview/album (FR-06), caption edit + parity (FR-05), per-post
delete (FR-07), frame-regen guards (FR-04), queue lifecycle (FR-02),
multi-account catalog (FR-11) and content-type rules (FR-08).

Run:  .venv/Scripts/python.exe tests/e2e/e2e_391_fr_verification.py
"""
from __future__ import annotations

import asyncio, os, shutil, sys, time
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "tests", "e2e"))
import httpx                 # noqa: E402
import fixture_app as fx     # noqa: E402


async def main() -> int:
    workdir = Path(".e2e391")
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    app = fx.make_app(workdir)
    headers = {"X-Init-Data": fx.init_data()}
    t = httpx.ASGITransport(app=app)
    fails = []

    def check(name, cond, detail=""):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(name)

    async with httpx.AsyncClient(transport=t, base_url="http://t") as c:
        # ---- discover seeded posts ----------------------------------------
        posts = (await c.get("/api/posts", headers=headers)).json()["posts"]
        by_kind = {}
        for p in posts:
            by_kind.setdefault(p["kind"], []).append(p)
        album = next((p for p in posts
                      if p.get("items") and len(p["items"]) == 3), None)
        single_video = next((p for p in posts if p["kind"] == "video"), None)
        check("fixture seeded posts", len(posts) >= 5, f"got {len(posts)}")
        check("an album post exists", album is not None)
        check("a single video post exists", single_video is not None)

        # ---- FR-06: full preview (all items + rendered caption + link) ----
        if album:
            d = (await c.get(f"/api/posts/{album['id']}", headers=headers)).json()
            check("FR-06 album preview: 3 items", len(d.get("items", [])) == 3,
                  f"items={len(d.get('items', []))}")
            check("FR-06 album preview: has link", bool(d.get("link")))
            check("FR-06 album preview: rendered_caption present",
                  isinstance(d.get("rendered_caption"), dict) and "text" in d["rendered_caption"])
            check("FR-06 album preview: has source", bool(d.get("source")))

        # ---- FR-05: caption edit (replace) -> preview reflects it ---------
        if single_video:
            vid = single_video["id"]
            new_cap = "Обновлённое описание 3.9.0"  # ASCII-safe for the console
            r = await c.put(f"/api/posts/{vid}/caption", headers=headers,
                            json={"caption": new_cap, "mode": "replace"})
            check("FR-05 caption replace: 200", r.status_code == 200, str(r.status_code))
            d = (await c.get(f"/api/posts/{vid}", headers=headers)).json()
            check("FR-05 caption parity: preview shows the edited caption",
                  new_cap in d.get("rendered_caption", {}).get("text", ""),
                  f"preview_len={len(d.get('rendered_caption', {}).get('text', ''))}")

        # ---- FR-07: per-post delete (soft delete -> gone from list) -------
        if album:
            aid = album["id"]
            r = await c.post(f"/api/posts/{aid}/delete", headers=headers)
            check("FR-07 post delete: 200", r.status_code == 200, str(r.status_code))
            after = (await c.get("/api/posts", headers=headers)).json()["posts"]
            check("FR-07 post delete: no longer listed",
                  all(p["id"] != aid for p in after), f"count now {len(after)}")

        # ---- FR-04: frame-regen guards ------------------------------------
        # album (multi-item) -> 409 (single videos only)
        if album:
            r = await c.post(f"/api/posts/{album['id']}/regenerate-frame", headers=headers)
            check("FR-04 frame regen on album: 409 (single videos only)",
                  r.status_code == 409, str(r.status_code))
        # a text post (non-video) -> 409 as well
        text_post = next((p for p in posts if p["kind"] == "text"), None)
        if text_post:
            r = await c.post(f"/api/posts/{text_post['id']}/regenerate-frame", headers=headers)
            check("FR-04 frame regen on text post: 409 (videos only)",
                  r.status_code == 409, str(r.status_code))

        # ---- FR-02: queue lifecycle ---------------------------------------
        q = (await c.get("/api/queue", headers=headers)).json()
        items = q.get("items", [])
        check("FR-02 queue list: non-empty", len(items) >= 5, f"got {len(items)}")
        check("FR-02 queue list: has counts", "counts" in q)
        by_status = {}
        for it in items:
            by_status.setdefault(it.get("status"), []).append(it)
        # cancel a 'pending' task (a pending/retry_wait task IS cancellable)
        pending = by_status.get("pending", [])
        if pending:
            r = await c.post(f"/api/queue/{pending[0]['id']}/cancel", headers=headers)
            check("FR-02 cancel pending task: 200", r.status_code == 200, str(r.status_code))
        # a mid-delivery 'sending' task must NOT be cancellable (it is actively
        # being delivered) -> 404. This is the correct safety guard.
        sending = by_status.get("sending", [])
        if sending:
            r = await c.post(f"/api/queue/{sending[0]['id']}/cancel", headers=headers)
            check("FR-02 cancel mid-delivery 'sending' task: refused (404)",
                  r.status_code == 404, str(r.status_code))
        # retry a dead_letter task (back to pending)
        dl = by_status.get("dead_letter", [])
        if dl:
            r = await c.post(f"/api/queue/{dl[0]['id']}/retry", headers=headers)
            check("FR-02 retry dead_letter: 200", r.status_code == 200, str(r.status_code))
        # bulk retry (specific ids) on a pending/retryable task
        if pending:
            r = await c.post("/api/queue/retry", headers=headers,
                             json={"task_ids": [pending[0]["id"]]})
            check("FR-02 bulk retry: 200 + retried>=0", r.status_code == 200
                  and r.json().get("retried", -1) >= 0, r.json().get("retried", "n/a"))

        # ---- FR-08: content-type rules (global) ---------------------------
        r = await c.get("/api/rules/global", headers=headers)
        check("FR-08 rules global: 200 + rules object",
              r.status_code == 200 and isinstance(r.json().get("rules"), dict),
              str(r.status_code))

        # ---- FR-11: multi-account catalog ---------------------------------
        acc = (await c.get("/api/accounts", headers=headers)).json()
        accounts = acc.get("accounts", [])
        check("FR-11 accounts list: has a primary account",
              len(accounts) >= 1 and any(a.get("is_primary") for a in accounts),
              f"got {len(accounts)}")
        # add a second (reading) account -- must not destroy historical data
        r = await c.post("/api/accounts", headers=headers, json={"username": "second_reader"})
        check("FR-11 add second account: 200 + id", r.status_code == 200 and r.json().get("id"),
              str(r.status_code))
        # historical posts still intact after adding an account
        still = (await c.get("/api/posts", headers=headers)).json()["count"]
        check("FR-11 adding account preserves historical posts", still >= 3, f"count={still}")

    print("\n" + ("ALL PASS" if not fails else f"FAILURES: {fails}"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
