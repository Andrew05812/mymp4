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

    res = frames.regenerate_frame(str(vid), out_dir=tmp_path, post_id=1, ffmpeg=ff)
    assert os.path.exists(res.path) and os.path.getsize(res.path) > 0
    assert res.width > 0 and res.height > 0
    # the frame must sit in the middle of the video (robust to ffmpeg duration
    # rounding): between 20% and 80% of the probed duration
    dur = frames.probe_duration(str(vid))
    assert dur > 0 and 0.2 * dur <= res.at_seconds <= 0.8 * dur

    # regenerate -> stable path, still a valid file
    res2 = frames.regenerate_frame(str(vid), out_dir=tmp_path, post_id=1, ffmpeg=ff)
    assert res2.path == res.path
    assert os.path.getsize(res2.path) > 0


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
