"""FR-09 E2E smoke: global /api/posts (no source_id) + count matches filters +
the "Посты" tab is present in the served page. In-process ASGI (real app).
Run:  .venv/Scripts/python.exe tests/e2e/e2e_390_global_posts.py
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "tests", "e2e"))
import fixture_app as fx
import httpx


def seed_multi_source(workdir: Path) -> None:
    conn = sqlite3.connect(str(workdir / "data" / "data.db"))
    now = time.time()
    # two UNIQUE sources the fixture does not use (fixture seeds 1001-1003)
    rows = [
        (9001, 1, -9001, 7001, None, "video", "video", "Испытание нового устройства", now - 1),
        (9001, 1, -9001, 7002, None, "photo", "photo", "Фото продукта", now - 2),
        (9002, 1, -9002, 8001, None, "text", "text", "Обзор фильма", now - 3),
        (9002, 1, -9002, 8002, None, "video", "video", "Трейлер релиза", now - 4),
    ]
    # 3.12.0: raw rows must carry the normalized search columns exactly as
    # the app write-path would. Normalization is Python str.lower (Unicode):
    # SQLite's lower() is ASCII-only and would leave Cyrillic uppercase
    # unsearchable.
    def _norm(t):
        return " ".join(str(t).lower().split())

    def _row(t):
        s, a, c, m, g, k, mt, cap, ts = t
        return (s, a, c, m, g, k, mt, cap, ts, _norm(cap), "")

    conn.executemany(
        "INSERT INTO posts (source_id,account_id,origin_chat,origin_msg_id,"
        " grouped_id,kind,media_type,caption,ts,caption_l,file_names_l) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [_row(t) for t in rows])
    conn.commit(); conn.close()


async def main() -> int:
    workdir = Path(".e2e390")
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    app = fx.make_app(workdir)
    seed_multi_source(workdir)
    headers = {"X-Init-Data": fx.init_data()}
    t = httpx.ASGITransport(app=app)
    fails = []

    def check(name, cond, detail=""):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(name)

    async with httpx.AsyncClient(transport=t, base_url="http://t") as c:
        # 1. global list: no source_id -> EVERYTHING (fixture + mine), count == len
        r = await c.get("/api/posts", headers=headers)
        j = r.json()
        check("global: HTTP 200", r.status_code == 200, str(r.status_code))
        check("global: count == len(posts)", j.get("count") == len(j.get("posts", [])),
              f"count={j.get('count')} len={len(j.get('posts', []))}")
        # my 4 posts must all be present in the global list
        my_ids = {7001, 7002, 8001, 8002}
        got_ids = {p.get("origin_msg_id") for p in j.get("posts", [])}
        check("global: contains all 4 of my posts", my_ids <= got_ids, f"got={sorted(x for x in got_ids if x)}")
        # global count >= per-source partitions (spans multiple sources)
        r1 = (await c.get("/api/posts", params={"source_id": 9001}, headers=headers)).json()
        r2 = (await c.get("/api/posts", params={"source_id": 9002}, headers=headers)).json()
        check("global count >= sum of my two sources", j.get("count", 0) >= r1["count"] + r2["count"])

        # 2. exact partition on my unique sources
        check("source_id=9001: exactly my 2", r1.get("count") == 2 and len(r1.get("posts", [])) == 2,
              f"count={r1.get('count')}")
        check("source_id=9002: exactly my 2", r2.get("count") == 2 and len(r2.get("posts", [])) == 2,
              f"count={r2.get('count')}")

        # 3. count respects text q (§8.1 + FR-09)
        r = await c.get("/api/posts", params={"q": "Трейлер"}, headers=headers)
        j = r.json()
        check("q='Трейлер': count == 1 == len(posts)", j.get("count") == 1 and len(j.get("posts", [])) == 1,
              f"count={j.get('count')} len={len(j.get('posts', []))}")

        # 4. count matches q with no match
        r = await c.get("/api/posts", params={"q": "нет-такого-текста"}, headers=headers)
        j = r.json()
        check("q=no-match: count == 0", j.get("count") == 0, f"count={j.get('count')}")

        # 5. kind filter on one of my sources (9001 has video+photo)
        r = await c.get("/api/posts", params={"source_id": 9001, "kind": "video"}, headers=headers)
        j = r.json()
        check("source 9001 kind=video: count == 1", j.get("count") == 1, f"count={j.get('count')}")

        # 6. the served page has the "Посты" tab + panel
        r = await c.get("/", headers=headers)
        html = r.text
        check("page: has tab-posts button", 'data-tab="posts"' in html)
        check("page: has ops-posts panel", 'id="ops-posts"' in html)
        check("page: has Посты label", "Посты" in html)

    print("\n" + ("ALL PASS" if not fails else f"FAILURES: {fails}"))
    return 0 if not fails else 1


if __name__ == "__main__":
    rc = asyncio.run(main())
    sys.exit(rc)
