"""3.9.0 / §8: the database connection is per-thread (ThreadLocalConnection),
so concurrent API + worker access never shares one sqlite3 connection.

A single shared connection (check_same_thread=False, no lock) is NOT safe:
concurrent use corrupts cursors and lets one thread's implicit transaction leak
into another's commit -- observed as 500s (`fetchone() -> None` on a
COUNT(*), `InterfaceError: bad parameter`) under concurrent API + worker load.

This test is the durable guard: it fires many CONCURRENT requests at a real
endpoint (sync endpoints run in the API threadpool -> each on its own
per-thread connection). If a shared-connection bug were reintroduced, this
would 500.
"""
from __future__ import annotations

import asyncio
import collections
import os
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "e2e"))
import fixture_app as fx  # noqa: E402


def test_concurrent_api_requests_no_500(tmp_path: Path) -> None:
    app = fx.make_app(Path(str(tmp_path)))
    headers = {"X-Init-Data": fx.init_data()}
    transport = httpx.ASGITransport(app=app)
    N = 200

    async def go() -> collections.Counter:
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            async def one() -> int:
                # list_accounts is a sync endpoint -> runs in the threadpool ->
                # its own per-thread connection. Concurrent = multi-threaded.
                return (await c.get("/api/accounts", headers=headers)).status_code
            return collections.Counter(
                await asyncio.gather(*[one() for _ in range(N)]))

    codes = asyncio.run(go())
    assert sum(codes.values()) == N
    # A shared-connection race manifests as 500 (or other 5xx) here.
    errors = {k: v for k, v in codes.items() if k >= 500}
    assert not errors, f"5xx under concurrent load: {dict(codes)}"
    assert codes.get(200, 0) == N
