# 3.15.6 (owner 3rd batch): the «Новый кадр» re-pick must be a DIFFERENT
# moment, and the owner may pin an exact second («цифра разброса кадра по
# времени, которую можно менять»). frames.regenerate_frame grew `at_seconds`
# (exact) and `avoid_seconds` (re-pick guarantee).
from __future__ import annotations

from app.core import frames as framesmod


class _R:
    def __init__(self, at):
        self.path = f"frame-x-{at}.jpg"
        self.at_seconds = at


def test_exact_seconds_is_used_verbatim(monkeypatch):
    seen = {}
    monkeypatch.setattr(framesmod, "find_ffmpeg", lambda: "ffmpeg")

    def fake_extract(video_path, *, out_dir, post_id, at_seconds, ffmpeg=None,
                     rng=None):
        seen["at"] = at_seconds
        return _R(at_seconds)

    monkeypatch.setattr(framesmod, "extract_frame", fake_extract)
    res = framesmod.regenerate_frame("v.mp4", out_dir=".", post_id=1,
                                     duration=100.0, at_seconds=12.5)
    assert seen["at"] == 12.5
    assert res.at_seconds == 12.5


def test_exact_seconds_is_clamped_inside_clip(monkeypatch):
    seen = {}
    monkeypatch.setattr(framesmod, "find_ffmpeg", lambda: "ffmpeg")

    def fake_extract(video_path, *, out_dir, post_id, at_seconds, ffmpeg=None,
                     rng=None):
        seen["at"] = at_seconds
        return _R(at_seconds)

    monkeypatch.setattr(framesmod, "extract_frame", fake_extract)
    # beyond the end -> clamped to 98% of the duration
    framesmod.regenerate_frame("v.mp4", out_dir=".", post_id=1,
                               duration=100.0, at_seconds=500.0)
    assert seen["at"] == 98.0
    # before the start -> floored at 0.1 (never negative)
    framesmod.regenerate_frame("v.mp4", out_dir=".", post_id=1,
                               duration=100.0, at_seconds=-5.0)
    assert seen["at"] == 0.1


def test_random_re_pick_avoids_the_previous_moment(monkeypatch):
    """Without at_seconds the pick stays random, but must differ from
    avoid_seconds by at least max(2s, 2% of duration)."""
    monkeypatch.setattr(framesmod, "find_ffmpeg", lambda: "ffmpeg")
    picks = iter([30.0, 30.5, 60.0])  # first two are too close to avoid=30.7
    monkeypatch.setattr(framesmod, "pick_sample_time",
                        lambda duration, rng=None: next(picks))
    seen = {}

    def fake_extract(video_path, *, out_dir, post_id, at_seconds, ffmpeg=None,
                     rng=None):
        seen["at"] = at_seconds
        return _R(at_seconds)

    monkeypatch.setattr(framesmod, "extract_frame", fake_extract)
    framesmod.regenerate_frame("v.mp4", out_dir=".", post_id=1,
                               duration=100.0, avoid_seconds=30.7)
    assert seen["at"] == 60.0  # re-picked twice, final pick is far enough


def test_no_avoid_means_single_random_pick(monkeypatch):
    monkeypatch.setattr(framesmod, "find_ffmpeg", lambda: "ffmpeg")
    calls = {"n": 0}

    def fake_pick(duration, rng=None):
        calls["n"] += 1
        return 42.0

    monkeypatch.setattr(framesmod, "pick_sample_time", fake_pick)
    seen = {}

    def fake_extract(video_path, *, out_dir, post_id, at_seconds, ffmpeg=None,
                     rng=None):
        seen["at"] = at_seconds
        return _R(at_seconds)

    monkeypatch.setattr(framesmod, "extract_frame", fake_extract)
    framesmod.regenerate_frame("v.mp4", out_dir=".", post_id=1, duration=100.0)
    assert seen["at"] == 42.0
    assert calls["n"] == 1