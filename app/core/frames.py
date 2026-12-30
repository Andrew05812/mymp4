"""Random-frame extraction for single videos (3.7.0).

For a single video with no usable thumbnail, generate a "random" frame from the
middle of the clip. Design goals:

- Never pick a frame in the first/last few percent (blank/transition frames,
  out-of-range).
- Probe the real duration so we never seek past the end.
- Extract to a temp file and only publish (rename/return) on success, so a
  failed generation never clobbers an existing frame.
- Bounded, non-blocking-friendly: the caller runs this in a background task.

FFmpeg is an external dependency; if it is unavailable or the file is corrupt
we raise FrameError and the caller keeps the previous frame.
"""
from __future__ import annotations

import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("tg-video.frames")

# Keep the sampled frame strictly inside [lo, hi] fraction of the duration.
SAMPLE_LO = 0.08
SAMPLE_HI = 0.92
_MIN_DURATION_FOR_FRAME = 2.0  # seconds; shorter clips have no good middle

FFMPEG_TIMEOUT = 60  # seconds per probe/extract step


class FrameError(Exception):
    """Raised when a frame cannot be generated (tool missing / corrupt file)."""


@dataclass
class FrameResult:
    path: str          # absolute path to the extracted frame file
    width: int
    height: int
    at_seconds: float


def find_ffmpeg() -> str | None:
    p = shutil.which("ffmpeg")
    if p:
        return p
    shutil.which("ffprobe")
    return p


def _run(cmd: list[str], timeout: float = FFMPEG_TIMEOUT) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def probe_duration(video_path: str) -> float:
    """Return the media duration in seconds (best effort) using ffprobe or ffmpeg."""
    video_path = str(video_path)
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            out = _run([ffprobe, "-v", "error", "-show_entries",
                        "format=duration", "-of", "default=nw=1:nk=1", video_path])
            m = re.search(r"(\d+(?:\.\d+)?)", out.stdout or "")
            if m:
                return float(m.group(1))
        except (subprocess.SubprocessError, ValueError):
            pass
    # Fallback: let ffmpeg report duration from its stderr.
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        try:
            out = _run([ffmpeg, "-i", video_path, "-f", "null", "-"])
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out.stderr or "")
            if m:
                h, mn, s = m.groups()
                return int(h) * 3600 + int(mn) * 60 + float(s)
        except subprocess.SubprocessError:
            pass
    return 0.0


def pick_sample_time(duration: float, *, rng: random.Random | None = None) -> float:
    """A random second strictly inside [lo, hi] fraction of the clip."""
    if duration < _MIN_DURATION_FOR_FRAME:
        raise FrameError("clip too short for a reliable frame")
    lo = duration * SAMPLE_LO
    hi = duration * SAMPLE_HI
    if hi <= lo:
        hi = duration - 0.1
    r = rng or random
    t = r.uniform(lo, hi)
    return round(min(max(t, 0.1), max(hi, 0.1)), 3)


def extract_frame(video_path: str, *, out_dir: str | Path, post_id: int,
                  at_seconds: float, fmt: str = "jpg",
                  ffmpeg: str | None = None,
                  rng: random.Random | None = None,
                  final_name: str | None = None) -> FrameResult:
    """Extract one frame at `at_seconds` and return the result.

    Writes to a temp file first; the final file is created only on success.
    3.16.0: `final_name` overrides the stable per-post name (used by the
    frame POOL: distinct slot files frame-<id>-p<k>.jpg).
    Raises FrameError on any failure (tool missing, corrupt file, bad seek).
    """
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FrameError("ffmpeg not found on PATH")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"frame-{post_id}-{at_seconds:.2f}.{fmt}"
    final = final.with_name(final_name or f"frame-{post_id}.{fmt}")  # stable name per post
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=f".{fmt}", dir=str(out_dir))
    os.close(tmp_fd)
    try:
        proc = _run([
            ff, "-y", "-ss", f"{at_seconds}", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "3", "-vf", "scale='min(960,iw)':-2",
            tmp_path,
        ])
        if proc.returncode != 0 or not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise FrameError(f"ffmpeg extract failed: {(proc.stderr or '')[-200:]}")
        # Atomic publish: replace any previous frame only on success.
        os.replace(tmp_path, final)
        tmp_path = None
        w, h = _read_dimensions(final, ff)
        return FrameResult(path=str(final), width=w, height=h, at_seconds=at_seconds)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _read_dimensions(img: Path, ffmpeg: str) -> tuple[int, int]:
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            out = _run([ffprobe, "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height",
                        "-of", "default=nw=1:nk=1", str(img)])
            lines = [line.strip() for line in (out.stdout or "").splitlines() if line.strip()]
            if len(lines) >= 2:
                return int(lines[0]), int(lines[1])
        except (subprocess.SubprocessError, ValueError):
            pass
    return 0, 0


def regenerate_frame(video_path: str, *, out_dir: str | Path, post_id: int,
                     duration: float | None = None,
                     ffmpeg: str | None = None,
                     rng: random.Random | None = None,
                     at_seconds: float | None = None,
                     avoid_seconds: float | None = None) -> FrameResult:
    """High-level: probe duration, pick a sample time, extract. Raises FrameError.

    3.15.6 (owner): `at_seconds` pins the frame to an EXACT second (clamped
    safely inside the clip); without it the moment stays random. Also: a
    random re-pick is guaranteed to differ from `avoid_seconds` by at least
    2% of the duration (owner: «генерируется будто бы такой же, это должен
    быть другой кадр»)."""
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FrameError(
            "ffmpeg is not installed; video frame generation is unavailable "
            "(install ffmpeg to enable thumbnails). Existing frames are kept.")
    duration = duration if duration is not None else probe_duration(video_path)
    if at_seconds is not None:
        # exact, owner-specified moment — clamped inside the safe band
        lo = min(max(float(at_seconds), 0.1), max(duration * 0.02, 0.1))
        hi = max(duration * 0.98, lo)
        at = round(min(max(float(at_seconds), lo), hi), 3)
    else:
        at = pick_sample_time(duration, rng=rng)
        if avoid_seconds is not None and duration > 0:
            min_gap = max(2.0, duration * 0.02)
            tries = 0
            while abs(at - float(avoid_seconds)) < min_gap and tries < 5:
                at = pick_sample_time(duration, rng=rng)
                tries += 1
    return extract_frame(video_path, out_dir=out_dir, post_id=post_id,
                         at_seconds=at, ffmpeg=ff, rng=rng)


# ---------------------------------------------------------------------------
# 3.16.0 frame POOL (owner: «перегенерация и сама генерация кадров должна
# быть мгновенной», «не засорять сервер постоянной загрузкой всех видео»).
# MTProto has no byte-range fetch, so a NEW video still needs one full
# download — but that download happens at intake anyway. Extract a small
# POOL of moments from that ONE file; manual regeneration then SWITCHES
# between ready moments with ZERO network I/O.
# ---------------------------------------------------------------------------

import json  # noqa: E402  (pool sidecar)

POOL_MOMENTS = (0.2, 0.5, 0.8)


def fast_prefix_bytes(size, duration, *, target_s: float = 300.0,
                      floor: int = 4 * 1024 * 1024,
                      cap: int | None = None) -> int:
    """3.24.0 — how many leading bytes a fast (audio-first) describe fetches.

    Owner: "a fixed 12 MiB often covers under a minute of speech — and
    people rarely talk in the first seconds". ADAPTIVE: cover ~target_s of
    the clip via the bitrate estimate, clamped to [floor, cap]. Without a
    known duration we fall back to the flat cap."""
    if cap is None:
        cap = PREFIX_CAP_BYTES
    try:
        size = int(size)
        duration = float(duration)
    except (TypeError, ValueError):
        return cap
    if size <= 0 or duration <= 0:
        return cap
    want = int(target_s * (size / duration)) + (1 << 20)
    return max(floor, min(want, cap))


def window_moments(center: float, window_s: float | None, count: int,
                   duration: float | None = None) -> list[float]:
    """3.23.0 — absolute frame moments inside a regeneration window.

    Owner: the seconds field marks the area around the CURRENT frame —
    backward and forward, n seconds TOTAL; with count>1 the frames are
    spread across that area at EQUAL spacing. A single frame with a
    window lands at a random offset inside it (repeating the action must
    actually move). Clamped to [0.1, duration-0.1] when known."""
    import random as _random
    count = max(1, int(count))
    w = float(window_s or 0.0)
    c = float(center or 0.0)
    if count == 1:
        at = c + (_random.uniform(-w / 2.0, w / 2.0) if w > 0 else 0.0)
        out = [round(float(at), 3)]
    else:
        if w <= 0:
            raise FrameError("a batch of frames needs a window in seconds")
        lo, hi = c - w / 2.0, c + w / 2.0
        out = [round(lo + i * (hi - lo) / (count - 1), 3)
               for i in range(count)]
    if duration is not None and float(duration) > 0:
        lo_m, hi_m = 0.1, max(0.1, float(duration) - 0.1)
        out = [min(max(x, lo_m), hi_m) for x in out]
    return out


def pool_path(frame_dir, post_id: int) -> Path:
    return Path(frame_dir) / f"frame-{post_id}.pool.json"


def extract_pool(video_path: str, *, out_dir: str | Path,
                 post_id: int, ffmpeg: str | None = None,
                 moments: tuple = POOL_MOMENTS,
                 total: float | None = None) -> list[FrameResult]:
    """Extract `moments` evenly-spread frames into distinct slot files and
    write the sidecar. Best-effort by contract: the caller wraps it in
    try/except (a failed pool must never break the normal frame flow).

    3.21.0: `total` overrides the probed duration. A PARTIAL (prefix) file
    reports the FULL clip length in its metadata, so the default fractions
    (0.2/0.5/0.8 of the whole clip) all fall beyond the bytes that were
    actually fetched — every moment failed and the pool stayed empty (prod:
    «no pool moments could be extracted», owner: «новый кадр не добавляется»).
    The prefix caller passes the covered moment as `total`."""
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FrameError("ffmpeg not found on PATH")
    if total is not None:
        try:
            duration = float(total)
        except (TypeError, ValueError):
            duration = 0.0
    else:
        duration = probe_duration(video_path)
    if duration < _MIN_DURATION_FOR_FRAME:
        raise FrameError("clip too short for a reliable frame pool")
    out_dir = Path(out_dir)
    results: list[FrameResult] = []
    errors = 0
    for k, frac in enumerate(moments):
        at = round(min(max(duration * frac, 0.1),
                       max(duration * SAMPLE_HI, 0.1)), 3)
        try:
            results.append(extract_frame(
                video_path, out_dir=out_dir, post_id=post_id, at_seconds=at,
                ffmpeg=ff, final_name=f"frame-{post_id}-p{k}.jpg"))
        except (FrameError, subprocess.SubprocessError):
            # 3.19.0: PARTIAL pools are allowed — a prefix-only file covers
            # the opening minutes, not the whole clip. Keep the moments that
            # worked; only a total failure raises.
            errors += 1
    if not results:
        raise FrameError("no pool moments could be extracted")
    pool_path(out_dir, post_id).write_text(
        json.dumps({"moments": [{"path": r.path, "at_seconds": r.at_seconds}
                                for r in results],
                    "partial": bool(errors)}, ensure_ascii=False),
        encoding="utf-8")
    return results


def load_pool(frame_dir, post_id: int) -> list[dict]:
    """The pool moments (possibly empty). Never raises: a corrupt/missing
    sidecar simply means 'no pool' and the caller falls back to download."""
    try:
        blob = json.loads(pool_path(frame_dir, post_id).read_text(
            encoding="utf-8"))
        moments = blob.get("moments") if isinstance(blob, dict) else None
        return moments if isinstance(moments, list) else []
    except (OSError, ValueError, AttributeError):
        return []


# 3.16.2: PARTIAL fetch planning (owner: «как при перемотке — грузить только
# нужный кусок»). upload.getFile(offset, limit) IS a real MTProto range fetch
# — the official player seeks exactly that way (prod-verified 27.12: ffmpeg
# extracts a frame from a prefix alone). A NEW frame at moment T only needs
# the file bytes from 0 up to ~T/duration of the file.
PREFIX_CAP_BYTES = 12 * 1024 * 1024  # auto-moment prefix cap
_PREFIX_MIN_BYTES = 1 << 20          # below this a whole file is cheap
_PREFIX_MIN_FILE_BYTES = 16 * 1024 * 1024  # below this: full download wins
# 3.21.0: a prefix pool below this covered-seconds budget is meaningless —
# the moments would all land in the first second(s) of the clip.
_MIN_POOL_COVER_S = 8.0


def prefix_plan(size, duration, at_seconds=None, *,
                cap: int = PREFIX_CAP_BYTES):
    """Decide whether a partial (prefix) fetch beats a whole download.

    Returns ``(want_bytes, at_seconds)`` or ``None`` when a prefix cannot
    help (unknown/zero duration, tiny files, moments too deep into the
    clip, or the prefix would cover ≥90% of the file anyway)."""
    try:
        size = int(size)
    except (TypeError, ValueError):
        return None
    if size <= _PREFIX_MIN_BYTES:
        return None
    if size < _PREFIX_MIN_FILE_BYTES:
        return None  # small files: the whole download is cheaper AND feeds
        # the pool build — a 2 MB prefix would save nothing meaningful
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        return None
    if duration <= 0:
        return None
    if at_seconds is None:
        import random as _rnd
        covered = min(cap / size, 0.35)
        at = round(duration * covered * _rnd.uniform(0.3, 0.9), 1)
    else:
        at = max(0.5, min(float(at_seconds), duration - 0.5))
        covered = min((at / duration) * 1.15 + 0.02, 1.0)
    want = min(int(size * covered) + (1 << 20), size)
    if want >= size * 0.9 or want < _PREFIX_MIN_BYTES:
        return None
    return want, at

