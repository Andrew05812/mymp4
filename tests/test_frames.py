"""Tests for single-video frame generation (3.7.0).

The pure logic (sample-time selection, short-clip guard, error handling) is
always tested. The real FFmpeg extraction path is tested when ffmpeg is present
on PATH (it is in the dev/CI environment); it is skipped otherwise so the suite
stays green on machines without the tool.
"""
from __future__ import annotations

import os
import random
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.core import frames

HAS_FFMPEG = frames.find_ffmpeg() is not None


def test_pick_sample_time_within_safe_band():
    rng = random.Random(1)
    for _ in range(50):
        t = frames.pick_sample_time(100.0, rng=rng)
        assert 8.0 - 1e-6 <= t <= 92.0 + 1e-6


def test_pick_sample_time_rejects_short_clip():
    with pytest.raises(frames.FrameError):
        frames.pick_sample_time(1.0)


def test_pick_sample_time_deterministic_with_seed():
    a = frames.pick_sample_time(50.0, rng=random.Random(7))
    b = frames.pick_sample_time(50.0, rng=random.Random(7))
    assert a == b


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not available")
def test_real_extract_and_regenerate(tmp_path):
    ff = frames.find_ffmpeg()
    vid = tmp_path / "v.mp4"
    subprocess.run(
        [ff, "-y", "-f", "lavfi", "-i", "testsrc=duration=8:size=320x240:rate=25",
         "-pix_fmt", "yuv420p", str(vid)],
        capture_output=True, timeout=60, check=True)
    assert frames.probe_duration(str(vid)) == pytest.approx(8.0, abs=0.3)
    dur = frames.probe_duration(str(vid))

    # Pass the (stable) probed duration explicitly so the assertion below is
    # deterministic: the design invariant is that the sampled frame is strictly
    # inside [SAMPLE_LO, SAMPLE_HI] of the clip (never the blank first/last few
    # percent). Earlier this asserted [0.2, 0.8], which was too tight for a
    # random pick in [0.08, 0.92] and caused intermittent false failures.
    res = frames.regenerate_frame(str(vid), out_dir=tmp_path, post_id=1, ffmpeg=ff, duration=dur)
    assert os.path.exists(res.path) and os.path.getsize(res.path) > 0
    assert res.width > 0 and res.height > 0
    assert frames.SAMPLE_LO * dur - 0.05 <= res.at_seconds <= frames.SAMPLE_HI * dur + 0.05

    # regenerate -> stable path (same file), still a valid file
    res2 = frames.regenerate_frame(str(vid), out_dir=tmp_path, post_id=1, ffmpeg=ff, duration=dur)
    assert res2.path == res.path
    assert os.path.getsize(res2.path) > 0


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not available")
def test_regen_makes_a_new_frame(tmp_path):
    """Re-generation must produce a NEW random frame (different pick), not
    silently return the previous one — verified with two distinct RNG seeds."""
    import random as _random
    ff = frames.find_ffmpeg()
    vid = tmp_path / "v.mp4"
    subprocess.run(
        [ff, "-y", "-f", "lavfi", "-i", "testsrc=duration=8:size=320x240:rate=25",
         "-pix_fmt", "yuv420p", str(vid)],
        capture_output=True, timeout=60, check=True)
    dur = frames.probe_duration(str(vid))
    r1 = frames.regenerate_frame(str(vid), out_dir=tmp_path, post_id=7, ffmpeg=ff,
                                 duration=dur, rng=_random.Random(1))
    r2 = frames.regenerate_frame(str(vid), out_dir=tmp_path, post_id=7, ffmpeg=ff,
                                 duration=dur, rng=_random.Random(99))
    # different seed -> a different sampled second (a genuinely new frame)
    assert r1.at_seconds != r2.at_seconds, \
        f"re-generation did not make a new frame: {r1.at_seconds} == {r2.at_seconds}"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not available")
def test_corrupt_video_raises(tmp_path):
    ff = frames.find_ffmpeg()
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"this is not a video")
    with pytest.raises(frames.FrameError):
        frames.regenerate_frame(str(bad), out_dir=tmp_path, post_id=1, ffmpeg=ff)


def test_missing_ffmpeg_raises(monkeypatch):
    monkeypatch.setattr(frames, "find_ffmpeg", lambda: None)
    with pytest.raises(frames.FrameError):
        frames.extract_frame("whatever", out_dir=tempfile.mkdtemp(),
                             post_id=1, at_seconds=1.0, ffmpeg=None)
