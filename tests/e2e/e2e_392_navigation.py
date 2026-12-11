"""3.9.0 FR-01 navigation / hyperlink audit (in-process ASGI, fixture app).

Verifies the honest-Telegram-link rule end-to-end:
- a post from a PUBLIC channel (known @username) gets a real, openable
  https://t.me/<username>/<msg_id> link to the ORIGINAL Telegram message;
- a post from a PRIVATE source (no public handle) gets an honest fallback
  (url=None + a reason) -- never a fabricated URL that "looks" right;
- every post detail carries its `source` (so source -> post navigation works)
  and the post -> original-message link.

Run:  .venv/Scripts/python.exe tests/e2e/e2e_392_navigation.py
"""
from __future__ import annotations

import asyncio, os, re, shutil, sys
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "tests", "e2e"))
import httpx                 # noqa: E402
import fixture_app as fx     # noqa: E402

# fixture source_id -> @username (None == private, no public handle)
SRC_USERNAME = {1001: "technoreview", 1002: "kinonahodki", 1003: None}
TG_URL = re.compile(r"^https://t\.me/([^/]+)/(\d+)$")


async def main() -> int:
    workdir = Path(".e2e392")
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
        posts = (await c.get("/api/posts", headers=headers)).json()["posts"]
        check("posts present to audit", len(posts) >= 4, f"got {len(posts)}")

        checked = 0
        saw_public_link = saw_private_fallback = False
        for p in posts:
            sid = p.get("source_id")
            d = (await c.get(f"/api/posts/{p['id']}", headers=headers)).json()
            # FR-01: every post detail exposes its source (source -> post nav)
            check(f"post {p['id']} has a source", bool(d.get("source")),
                  f"source_id={sid}")
            link = d.get("link")
            if not isinstance(link, dict):
                check(f"post {p['id']} link is a dict", False, repr(link)[:40])
                continue
            url = link.get("url")
            expected_user = SRC_USERNAME.get(sid)
            if expected_user:
                # public channel -> real openable t.me link to the original message
                m = TG_URL.match(url or "")
                ok = bool(m) and m.group(1) == expected_user
                check(f"FR-01 public link for src {sid}", ok,
                      f"url={url!r} (want t.me/{expected_user}/<id>)")
                saw_public_link = saw_public_link or ok
            else:
                # private source -> honest fallback: NO fabricated URL
                check(f"FR-01 private fallback for src {sid}",
                      url is None and bool(link.get("reason")),
                      f"url={url!r} reason={link.get('reason')!r}")
                saw_private_fallback = saw_private_fallback or (url is None)
            checked += 1

        check("audited multiple posts", checked >= 4, f"{checked}")
        check("saw at least one real public t.me link", saw_public_link)
        check("saw an honest private fallback (no fabricated URL)",
              saw_private_fallback)

        # ---- 3.10.1 FR-01: queue/history -> post navigation contract ---------
        # The UI renders an "Открыть пост" button on queue/history rows exactly
        # when the row carries a post_id; the server must expose it (queue rows
        # have the column; events are enriched via the queue_task_id join).
        import sqlite3 as _s3, time as _t
        anchor = (await c.get("/api/posts", headers=headers)).json()["posts"][0]
        s3 = _s3.connect(str(workdir / "data" / "data.db"), timeout=10)
        s3.execute(
            "INSERT INTO queue(source_id, tg_msg_id, media_type, detected_at,"
            " enqueued_at, attempts, status, idempotency, post_id)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (anchor["source_id"], 9001, "video", _t.time(), _t.time(), 1,
             "succeeded", "e2e:9001", anchor["id"]))
        qid = s3.execute("SELECT last_insert_rowid()").fetchone()[0]
        s3.execute(
            "INSERT INTO events(ts, etype, source_id, status, queue_task_id, detail)"
            " VALUES(?,?,?,'delivered',?, 'e2e nav check')",
            (_t.time(), "video.delivered", anchor["source_id"], qid))
        s3.commit()
        s3.close()

        qd = (await c.get("/api/queue", headers=headers)).json()
        task = next((x for x in qd["items"] if x["id"] == qid), None)
        check("3.10.1 queue row exposes post_id (Открыть пост)",
              task is not None and task.get("post_id") == anchor["id"],
              f"task post_id={task and task.get('post_id')}")
        evd = (await c.get("/api/events", headers=headers)).json()
        ev = next((x for x in evd["items"] if x.get("queue_task_id") == qid), None)
        check("3.10.1 event enriched with post_id (history navigation)",
              ev is not None and ev.get("post_id") == anchor["id"],
              f"event post_id={ev and ev.get('post_id')}")

    print("\n" + ("ALL PASS" if not fails else f"FAILURES: {fails}"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
