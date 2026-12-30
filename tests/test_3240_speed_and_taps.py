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
    # 3.24.1: describe uses fetch_prefix_cached; frames use the post-stable
    # _frame_prefix helper — both go through an on-disk cache.
    assert "fetch_prefix_cached(" in ops, ops.count("fetch_prefix_cached(")
    assert "_frame_prefix(" in ops and "frame prefix cache hit" in ops
    # the raw uncached fetch must only survive inside media_cache itself
    assert "await media_cache.fetch_prefix(" not in ops
    # faster cold fetch: 12 parallel chunk workers
    assert ops.count("workers=12") >= 2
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