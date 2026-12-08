"""3.8.0 perf: measure the posts list hot-path on a large dataset.

Compares the 3.8.0 batched hydration (list_for_source -> 2 queries) against the
pre-3.8.0 N+1 behavior (1 posts-query + 1 items-query per post) at the same page
size, reporting p50/p95/p99 latency. Pure over sqlite — no Telegram, no network.

Run:  .venv/Scripts/python.exe tests/e2e/perf_benchmark.py
"""
from __future__ import annotations

import os
import sqlite3
import statistics
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

from app.core.db import Database          # noqa: E402
from app.core.posts import PostStore      # noqa: E402

N_POSTS = 500        # posts belonging to one source
ITEMS_PER = 2        # items per post (album-like)
LIMIT = 100          # page size (the /api/posts default)
N_RUNS = 300         # samples per config


def build(path: str, n_posts: int, items_per: int) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    Database(conn)  # runs migrations to CURRENT_VERSION (adds item columns)
    now = time.time()
    posts = [(1005, 1, -1, 1_000_000 + i, None, "video", "video",
              f"caption {i}", now - i) for i in range(n_posts)]
    conn.executemany(
        "INSERT INTO posts (source_id, account_id, origin_chat, origin_msg_id,"
        " grouped_id, kind, media_type, caption, ts) VALUES (?,?,?,?,?,?,?,?,?)",
        posts)
    items = []
    for i in range(n_posts):          # post i (0-based) has AUTOINCREMENT id i+1
        pid = i + 1
        for pos in range(1, items_per + 1):
            items.append((pid, pos, 1_000_000 + i + 100_000 * pos, "video",
                          f"ref{i}-{pos}"))
    conn.executemany(
        "INSERT INTO post_items (post_id, pos, origin_msg_id, media_type, file_ref)"
        " VALUES (?,?,?,?,?)", items)
    conn.commit()
    return conn


def pctl(xs: list, p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def time_fn(fn, n: int) -> list:
    lat = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        lat.append((time.perf_counter() - t0) * 1000.0)  # ms
    return lat


def main() -> None:
    d = tempfile.mkdtemp(prefix="perf-")
    conn = build(os.path.join(d, "t.db"), N_POSTS, ITEMS_PER)
    ps = PostStore(conn)

    # 3.8.0: batched hydration (the current list_for_source).
    lat_batched = time_fn(lambda: ps.list_for_source(1005, limit=LIMIT), N_RUNS)

    # Pre-3.8.0: the actual old path — 1 posts-query + _hydrate (1 items-query)
    # per post in the page (N+1). Building the Posts keeps it a fair comparison
    # with the batched version (which also constructs the same Post objects).
    def n_plus_one():
        rows = conn.execute(
            "SELECT * FROM posts WHERE source_id=? AND deleted_at IS NULL"
            " ORDER BY ts DESC LIMIT ?", (1005, LIMIT)).fetchall()
        return [ps._hydrate(r) for r in rows]
    lat_nplus1 = time_fn(n_plus_one, N_RUNS)

    print(f"dataset : {N_POSTS} posts x {ITEMS_PER} items = {N_POSTS*ITEMS_PER} items"
          f" for source 1005; page LIMIT={LIMIT}; {N_RUNS} samples each\n")
    print(f"{'config':<20}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}{'mean ms':>9}")
    for name, lat in (("N+1 (pre-3.8.0)", lat_nplus1),
                      ("batched (3.8.0)", lat_batched)):
        print(f"{name:<20}{pctl(lat,50):>9.3f}{pctl(lat,95):>9.3f}"
              f"{pctl(lat,99):>9.3f}{statistics.mean(lat):>9.3f}")
    s50 = pctl(lat_nplus1, 50) / (pctl(lat_batched, 50) or 1e-9)
    s95 = pctl(lat_nplus1, 95) / (pctl(lat_batched, 95) or 1e-9)
    print(f"\np50 speedup (batched vs N+1): {s50:.1f}x   "
          f"p95 speedup: {s95:.1f}x")
    conn.close()


if __name__ == "__main__":
    main()
