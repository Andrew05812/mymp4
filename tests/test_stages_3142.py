"""3.14.2 (task 5) — stage-timeline diagnostics for TTFB diagnosis.

telegram_range_stream accepts an optional `stages` dict + `t_route`
monotonic origin and fills numeric offsets: iter_open_pre / iter_open /
first_chunk. The HTTP route adds route/auth/resolve/sem/first_http. The
contract tested here:

1. every stage is populated, in non-decreasing order, as a float ms offset
   measured from t_route;
2. first_chunk - iter_open is the observable GetFile round-trip boundary;
3. _fmt_stages renders ONLY "key=+ms" numeric pairs — the production log
   line can never carry ticket values or headers.
"""
from __future__ import annotations

import asyncio
import re
import time

from app.api import ops as opsmod
from app.core import media_stream

from tests.test_media_stream_3120 import FakeStreamClient


def _collect_sync(gen):
    async def _run():
        out = []
        async for c in gen:
            out.append(c)
        return out
    return asyncio.run(_run())


def test_stage_offsets_are_populated_and_monotonic():
    payload = bytes(range(256)) * 900  # 230_400 bytes (< one 512 KB chunk)
    client = FakeStreamClient(payload=payload)
    stages: dict = {"route": 0.0}
    t_route = time.perf_counter() - 0.05  # pretend the route started 50 ms ago
    chunks = _collect_sync(media_stream.telegram_range_stream(
        client, client._Msg(1, len(payload)), start=0,
        end=len(payload) - 1,
        file_size=len(payload), log_id="test", stages=stages,
        t_route=t_route))
    assert b"".join(chunks) == payload
    for key in ("iter_open_pre", "iter_open", "first_chunk"):
        assert key in stages, f"missing stage {key}: {stages}"
        assert isinstance(stages[key], float)
    assert stages["iter_open_pre"] <= stages["iter_open"] <= stages["first_chunk"]
    # offsets are measured from t_route -> they include the 50 ms lead-in
    assert stages["iter_open"] >= 45.0


def test_fmt_stages_renders_numeric_only():
    stages = {"first_chunk": 123.4, "route": 0.0, "resolve": 45.6,
              "sem": 46.0, "first_http": 130.0}
    line = opsmod._fmt_stages(stages)
    # keys are sorted by _fmt_stages (stable, greppable output)
    assert line == ("first_chunk=+123 first_http=+130 resolve=+46 "
                    "route=+0 sem=+46")
    # only "key=+int" pairs separated by spaces can appear for numeric input
    assert re.fullmatch(r"[a-z_]+=[+-]?\d+(\s+[a-z_]+=[+-]?\d+)*", line)


def test_stage_kwargs_are_optional_backwards_compatible():
    # existing callers pass no stages/t_route — must keep working unchanged
    payload = b"abcde"
    client = FakeStreamClient(payload=payload)
    chunks = _collect_sync(media_stream.telegram_range_stream(
        client, client._Msg(1, len(payload)), start=1, end=3,
        file_size=len(payload)))
    assert b"".join(chunks) == b"bcd"