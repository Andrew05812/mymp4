"""3.8.0 load test: absolute p50/p95/p99 for the key Mini App endpoints on a
moderate dataset (500 posts, 3000 queue rows for one source), in-process via
httpx ASGITransport (no network; the real app + a valid signed initData).

Run:  .venv/Scripts/python.exe tests/e2e/perf_endpoints.py
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import statistics
import sys
import time
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "tests", "e2e"))

import httpx                 # noqa: E402
import fixture_app as fx     # noqa: E402

N = 300


def pctl(xs: list, p: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def bulk(workdir: Path) -> None:
    """Bulk-load one source (1005) with 500 posts/1000 items + 3000 queue rows."""
    conn = sqlite3.connect(str(workdir / "data" / "data.db"))
    now = time.time()
    posts = [(1005, 1, -1, 1_000_000 + i, None, "video", "video",
              f"caption {i}", now - i) for i in range(500)]
    conn.executemany(
        "INSERT INTO posts (source_id,account_id,origin_chat,origin_msg_id,"
        " grouped_id,kind,media_type,caption,ts) VALUES (?,?,?,?,?,?,?,?,?)", posts)
    items = []
    for i in range(500):
        for pos in (1, 2):
            items.append((i + 1, pos, 1_000_000 + i + 100_000 * pos, "video",
                          f"ref{i}-{pos}"))
    conn.executemany(
        "INSERT INTO post_items (post_id,pos,origin_msg_id,media_type,file_ref)"
        " VALUES (?,?,?,?,?)", items)
    q = []
    for i in range(3000):
        st = ("pending", "processing", "succeeded", "failed")[i % 4]
        q.append((1005, 2_000_000 + i, None, "video", now - i, now - i,
                  None, (now - 1000 if st == "succeeded" else None), i % 3, st,
                  None, None, None, None, None, None, f"idem-{i}"))
    conn.executemany(
        "INSERT INTO queue (source_id,tg_msg_id,grouped_id,media_type,"
        " detected_at,enqueued_at,started_at,completed_at,attempts,status,"
        " lease_until,lease_owner,next_attempt_at,last_error,destination,"
        " correlation,idempotency) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        q)
    conn.commit()
    conn.close()


async def main() -> None:
    workdir = Path(".perf-endpoints")
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    app = fx.make_app(workdir)
    bulk(workdir)
    headers = {"X-Init-Data": fx.init_data()}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        async def hit(path: str) -> float:
            t0 = time.perf_counter()
            r = await c.get(path, headers=headers)
            if r.status_code != 200:
                print(f"  ! {path} -> {r.status_code}")
            return (time.perf_counter() - t0) * 1000.0

        for _ in range(30):
            await hit("/healthz")  # warmup
        print(f"dataset: source 1005 = 500 posts / 1000 items + 3000 queue rows;"
              f" N={N} each (in-process ASGI)\n")
        print(f"{'endpoint':<22}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}"
              f"{'mean ms':>9}")
        for name, path in (
            ("healthz", "/healthz"),
            ("api/state", "/api/state"),
            ("api/posts (100)", "/api/posts?source_id=1005&limit=100"),
            ("api/queue (100)", "/api/queue?limit=100"),
            ("api/monitoring", "/api/monitoring"),
        ):
            lat = [await hit(path) for _ in range(N)]
            print(f"{name:<22}{pctl(lat,50):>9.2f}{pctl(lat,95):>9.2f}"
                  f"{pctl(lat,99):>9.2f}{statistics.mean(lat):>9.2f}")


if __name__ == "__main__":
    asyncio.run(main())
