"""3.27.0 — automatic frame backfill for delivered SINGLE videos.

Owner (paraphrased): frames are needed for ALL single videos so the card
shows what happens in the clip, WITHOUT downloading the video — and the ONLY
skip cases are (1) an album with more than one video and (2) a post that
already HAS a frame (the owner then verifies it himself and may regenerate
it from the Mini App). The 3.26.0 fast-forward delivery moves zero bytes,
so no frame was ever produced for new posts (prod: 200 frames for 5218
posts, 1 of the last 40).

This loop closes the gap at a gentle pace: it resolves the origin
message, byte-range-fetches a PREFIX (``upload.getFile`` — never the whole
video), and extracts one representative frame locally with ffmpeg. The
prefix cache is the SAME per-post ``frame-<id>.bin`` the ops regen
endpoint uses, so a frame the owner regenerates later is also free here.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

log = logging.getLogger("tg-video.frame-backfill")

_VIDEO_TYPES = ("video", "animation", "video_note")
_THUMB_MARK = "thumb_attached"   # origin video ships its own preview
_SKIP_MARK = "frame_skipped"     # origin gone / undecodable prefix — do NOT retry


def pick_pending(conn, limit: int = 10):
    """Single video posts with no frame and no pool yet.

    Skips: soft-deleted posts, albums (grouped_id set or >1 stored item —
    the owner's «больше одного видео в альбоме» case), posts that already
    have a frame, and posts previously marked thumb_attached/frame_skipped.
    Newest first so the owner SEES frames appear on fresh posts."""
    marks = ",".join("?" * len(_VIDEO_TYPES))
    # Single-video check: EVERY post (album or not) carries its items in
    # post_items — an album has 2+ rows, a single video exactly 1 (prod:
    # 5268 of 5218 posts have items). "NOT EXISTS" would exclude everything;
    # the owner's skip case is «больше одного видео в альбоме» only.
    rows = conn.execute(
        "SELECT p.* FROM posts p "
        "WHERE p.deleted_at IS NULL "
        "AND (p.frame_path IS NULL OR p.frame_path = '') "
        "AND p.frame_source NOT IN (?, ?) "
        "AND p.grouped_id IS NULL "
        f"AND p.media_type IN ({marks}) "
        "AND (SELECT COUNT(*) FROM post_items pi WHERE pi.post_id = p.id) < 2 "
        "ORDER BY p.ts DESC LIMIT ?",
        (_THUMB_MARK, _SKIP_MARK, *_VIDEO_TYPES, int(limit)),
    ).fetchall()
    return rows


def _mark(conn, post_id: int, source: str) -> None:
    conn.execute("UPDATE posts SET frame_source=? WHERE id=?",
                 (source, int(post_id)))
    conn.commit()


def adopt_pool(conn, frame_dir, post_id: int) -> bool:
    """A pool extracted earlier (frame-<id>-p*.jpg) with no frame_path on
    the post yet: adopt the newest slot — zero network."""
    files = sorted(Path(frame_dir).glob(f"frame-{int(post_id)}-p*.jpg"))
    if not files:
        return False
    newest = max(files, key=lambda p: p.stat().st_mtime)
    conn.execute(
        "UPDATE posts SET frame_path=?, frame_source='auto' WHERE id=?",
        (str(newest), int(post_id)))
    conn.commit()
    return True


async def auto_frame_for_post(client, conn, post, frame_dir,
                              cache_dir) -> str | None:
    """One best-effort frame for a single video post.

    Returns 'auto' (freshly extracted), 'pool' (adopted), 'thumb_attached'
    or 'skipped:<why>' (terminal) or None (transient — retried later)."""
    post_id = int(post["id"])
    frame_dir = Path(frame_dir)
    if adopt_pool(conn, frame_dir, post_id):
        return "pool"
    from app.core import frames, media_cache
    chat = post["origin_chat"]
    msg_id = int(post["origin_msg_id"])
    try:
        m = await media_cache._resolve_message(client, chat, msg_id)
    except Exception:
        return None  # transient (resolve hiccup / FloodWait): retry later
    doc = getattr(m, "video", None) or getattr(m, "document", None)
    if doc is None:
        _mark(conn, post_id, _SKIP_MARK)
        return "skipped:no-doc"
    # NOTE (prod, 3.27.0): do NOT skip on doc.thumbs — Telethon reports
    # server-generated VideoSize PLACEHOLDERS for every video, so the check
    # marked all 5000+ posts 'thumb_attached' without generating anything.
    # The owner's «уже есть прилагающийся кадр» case is covered upstream:
    # pick_pending already excludes posts that HAVE a frame or pool.
    size = int(getattr(doc, "size", 0) or 0)
    if size <= 0:
        _mark(conn, post_id, _SKIP_MARK)
        return "skipped:no-size"
    dur = None
    for a in (getattr(doc, "attributes", None) or []):
        d = getattr(a, "duration", None)
        if d:
            try:
                dur = float(d)
            except (TypeError, ValueError):
                pass
            break
    plan = frames.prefix_plan(size, dur)
    if plan is not None:
        want, at = plan
    else:
        want = frames.fast_prefix_bytes(size, dur, target_s=120.0)
        at = 1.0
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    pth = cache_dir / f"frame-{post_id}.bin"  # SAME key as the ops regen cache
    try:
        if pth.is_file() and pth.stat().st_size >= want:
            data = pth.read_bytes()[:want]
        else:
            data = await media_cache.fetch_prefix(client, doc, want,
                                                  workers=12)
            if not data or len(data) < (1 << 17):
                return None  # too short / transient: retry, cache nothing
            tmp = pth.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(pth)
    except OSError as exc:
        log.warning("auto frame post=%s prefix io failed: %s", post_id, exc)
        return None
    vpath = cache_dir / f"{post_id}-prefix.mp4"
    vpath.write_bytes(data)
    try:
        res = frames.extract_frame(str(vpath), out_dir=str(frame_dir),
                                   post_id=post_id, at_seconds=at)
    except Exception as exc:
        # A prefix ffmpeg cannot decode will never decode: stop retrying.
        _mark(conn, post_id, _SKIP_MARK)
        log.info("auto frame post=%s extract failed: %s", post_id,
                 str(exc)[:120])
        return "skipped:extract"
    finally:
        try:
            vpath.unlink(missing_ok=True)
        except OSError:
            pass
    conn.execute(
        "UPDATE posts SET frame_path=?, frame_source='auto' WHERE id=?",
        (str(res.path), post_id))
    conn.commit()
    return "auto"


def _connected(client) -> bool:
    try:
        val = client.is_connected
        if callable(val):
            val = val()
        return bool(val)
    except Exception:
        return True


async def run_once(client, conn, frame_dir, *, batch: int = 20,
                   concurrency: int = 4) -> list:
    """One backfill pass: up to `batch` posts, up to `concurrency` in
    parallel (each frame is dominated by the prefix range-fetch over
    MTProxy — 3-4 in flight keep the pipe busy without starving the
    delivery queue, which is near-empty now). Returns the result list."""
    cache_dir = Path(frame_dir).parent / "media-cache"
    rows = pick_pending(conn, limit=batch)
    if not rows:
        return []
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def _one(post):
        async with sem:
            try:
                r = await auto_frame_for_post(client, conn, post,
                                              frame_dir, cache_dir)
                if r:
                    log.info("auto frame post=%s -> %s", post["id"], r)
                return r
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("auto frame post=%s failed: %s",
                            post["id"], str(exc)[:120])
                return None

    return await asyncio.gather(*[_one(p) for p in rows])


async def backfill_loop(client, conn, frame_dir, *, interval: float = 30.0,
                        batch: int = 20, concurrency: int = 4,
                        pause=None) -> None:
    """Background pace: `batch` frames per pass, `concurrency` in parallel,
    `interval` seconds between passes. Delivery is never blocked — this runs
    on its own task and only reads the shared client."""
    while True:
        try:
            if _connected(client):
                await run_once(client, conn, frame_dir, batch=batch,
                               concurrency=concurrency)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("frame backfill iteration error")
        await asyncio.sleep(max(5.0, float(interval)))