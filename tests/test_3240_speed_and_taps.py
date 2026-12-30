"""3.24.0 — adaptive fast-prefix + frame prefix cache + tap fallback ladder."""
import re
from pathlib import Path

from app.core import frames


def test_fast_prefix_bytes_adaptive_and_clamped():
    cap = frames.PREFIX_CAP_BYTES
    # low bitrate long clip: 300 s of audio fits WELL under the 12 MiB cap
    bps = 20_000  # 20 KB/s
    n = frames.fast_prefix_bytes(3600 * bps, 3600)  # a 72 MB, 1 h clip
    assert 4 * 1024 * 1024 <= n <= cap
    assert n < cap  # adaptive actually saves network on slow clips
    # high bitrate clip: the clamp keeps the old 12 MiB
    assert frames.fast_prefix_bytes(2_000_000_000, 60) == cap
    # unknown duration -> flat cap (old behaviour)
    assert frames.fast_prefix_bytes(10_000_000, None) == cap
    assert frames.fast_prefix_bytes(0, 100) == cap


def test_ops_uses_cached_prefix_and_more_workers():
    ops = Path("app/api/ops.py").read_text(encoding="utf-8")
    # every frame/describe prefix fetch goes through the ON-DISK cache
    assert ops.count("fetch_prefix_cached(") >= 3, ops.count(
        "fetch_prefix_cached(")
    # the raw fetch_prefix must only survive inside media_cache itself
    assert "await media_cache.fetch_prefix(" not in ops
    # faster cold fetch: 12 parallel chunk workers at both call sites
    assert ops.count("workers=12") >= 3
    assert "prefix cache hit" in ops


def test_index_tap_fallback_ladder():
    idx = Path("index.html").read_text(encoding="utf-8")
    # 3.24.0: openTelegramLink alone silently does nothing on some clients
    # (owner beacon evidence) — a visibility-checked location fallback and
    # its own beacon must exist.
    assert "visibilityState !== 'visible'" in idx
    assert "fallback:location" in idx
    m = re.search(r"openTelegramLink\(u\);\n\s*//", idx)
    assert m, "the fallback must sit right after openTelegramLink"