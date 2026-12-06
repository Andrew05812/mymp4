"""3.7.4 — FFmpeg graceful degradation.

The GMKtec K12 production host has **no ffmpeg/ffprobe installed**. The app must
run, start, and send without it: video frame (thumbnail) generation is the ONLY
ffmpeg-dependent feature, and it is on-demand (``POST /api/posts/{id}/regenerate-frame``),
never part of the capture/send/forward flow. These tests lock in the degradation
contract by simulating a host without ffmpeg (``shutil.which`` -> None):

  * the tool is reported as absent;
  * ``probe_duration`` degrades best-effort (0.0, never raises);
  * ``extract_frame`` raises a clear, catchable FrameError;
  * ``regenerate_frame`` reports an ACCURATE, actionable "ffmpeg not installed"
    message (not a misleading "clip too short");
  * the caption renderer (the actual send path) works with no ffmpeg at all.
"""
from __future__ import annotations

import shutil

import pytest

from app.core import frames


@pytest.fixture
def no_ffmpeg(monkeypatch):
    """Simulate a host with no ffmpeg/ffprobe on PATH (like GMKtec K12)."""
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)


def test_find_ffmpeg_reports_absent(no_ffmpeg):
    assert frames.find_ffmpeg() is None


def test_probe_duration_best_effort_never_raises(no_ffmpeg):
    # best-effort: returns 0.0 for a path it cannot probe, and does NOT raise
    assert frames.probe_duration("/does/not/exist.mp4") == 0.0


def test_extract_frame_raises_clear_frameerror(no_ffmpeg, tmp_path):
    with pytest.raises(frames.FrameError) as e:
        frames.extract_frame("/x.mp4", out_dir=tmp_path, post_id=1, at_seconds=1.0)
    assert "ffmpeg not found" in str(e.value)


def test_regenerate_frame_reports_accurate_ffmpeg_error(no_ffmpeg, tmp_path):
    # The improvement in 3.7.4: without ffmpeg the error must be actionable and
    # must NOT be the misleading "clip too short" that a 0.0 probe would surface.
    with pytest.raises(frames.FrameError) as e:
        frames.regenerate_frame("/x.mp4", out_dir=tmp_path, post_id=1)
    msg = str(e.value).lower()
    assert "ffmpeg" in msg
    assert "install" in msg
    assert "clip too short" not in msg


def test_send_path_caption_render_is_ffmpeg_independent(no_ffmpeg, db):
    # The actual send path renders the caption WITHOUT any ffmpeg involvement.
    from app.core import posts
    from app.core.post_render import render_post_caption
    ps = posts.PostStore(db.conn)

    class _V:
        file_id = "BAh7CD"
        duration = 10
        width = 640
        height = 480

    class _Msg:
        id = 42
        text = "a video clip"
        video = _V()
        photo = None
        document = None
        gif = False
        video_note = None
        animation = None
        grouped_id = None

    p = ps.capture_single(source_id=-1001, origin_chat=-1001, origin_msg_id=42,
                          message=_Msg())
    assert p.kind == "video"
    caption = render_post_caption(p).text
    assert isinstance(caption, str)  # rendered with no ffmpeg present
