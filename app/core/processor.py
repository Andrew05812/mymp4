"""Processing pipeline: turns a claimed queue task into a delivered media.

Re-fetches the original Telegram message by id (so the queue survives
restarts), applies the effective rules, enforces dedup, renders the caption
and forwards to the destination topic. Albums are sent as one group where
Telegram permits it, with a documented per-item fallback.
"""
from __future__ import annotations

import asyncio
import logging
import os

from telethon.errors import FloodWaitError, ServerError

from app.core import rules
from app.core.dedup import fingerprint_from_media
from app.core.events import Ev

log = logging.getLogger("tg-video.processor")

# 3.26.0 (owner: «там же не нужно ничего скачивать, чисто переслать»):
# deliver via Telegram's OWN server-side forward (messages.forwardMessages)
# instead of download-then-re-upload. A forward is an instant server-side
# copy — zero bytes cross MTProxy — after which the caption is edited in
# place. Set QUEUE_FAST_FORWARD=0 to force the historical upload path
# (e.g. when the «frame + video» album or the forward attribution must be
# preserved exactly).
_FAST_FORWARD = os.environ.get(
    "QUEUE_FAST_FORWARD", "1").strip().lower() not in ("0", "false", "no")

# 3.13.0 T2.1: after a send error we cannot always know Telegram's verdict.
# FloodWait / rejection RPC errors (4xx) PROVE the request was not delivered
# -> a retry is safe. A timeout, a dropped connection, or a 5xx server error
# do NOT prove it: the request may have been delivered and only the ack was
# lost. Re-sending blindly in that case duplicates the video (the 3.7.x
# album-dup incident, D-357-2). Such errors mark the task delivery_unknown:
# the operator checks the destination and explicitly re-runs (verify-retry),
# the same contract the album path already uses.
def _ambiguous_send_error(exc: BaseException) -> bool:
    """True when a send failure cannot prove Telegram's verdict."""
    if isinstance(exc, FloodWaitError):
        return False
    # Network-level ambiguity: builtin TimeoutError (including
    # asyncio.TimeoutError on 3.11+) and builtin ConnectionError (Telethon
    # 1.45 raises it on disconnect; also covers resets/refusals). NOTE:
    # TimeoutError is NOT a subclass of ConnectionError (both are OSError).
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    # RPC 5xx: the server may have processed the request. Direct return is
    # strictly equivalent (SIM103): the FloodWait guard above runs first and
    # isinstance() already yields a bool -- the result is True iff the
    # exception is a ServerError, exactly as the old if/return False did.
    # FloodWaitError is NOT a ServerError subclass (MRO verified: FloodError
    # -> RPCError), and the Timeout/Connection guard above is unchanged.
    return isinstance(exc, ServerError)


def _sent_msg_ids(res) -> list:
    """3.15.5: extract the delivered message id(s) from a Telethon send_file
    result. Telethon returns a single Message for one file and a LIST of
    Messages for an album (one per group element)."""
    if res is None:
        return []
    items = res if isinstance(res, list) else [res]
    ids = []
    for m in items:
        mid = getattr(m, "id", None)
        if mid:
            ids.append(int(mid))
    return ids

ALBUM_SETTLE = 1.5      # seconds to wait for album siblings to arrive
INDIVIDUAL_ALBUM_GAP_S = 2.0  # 3.27.15: pause between individual sends
ALBUM_WINDOW = 60       # message-id window used to collect an album


class AlbumIntegrityError(Exception):
    """The fetched album group cannot be proven complete (FR-03 P0).

    ``permanent=True`` means no automatic retry can repair it (missing
    element, over-cap group, composition mismatch) — dead_letter with
    diagnostics. ``permanent=False`` means the CHECK itself could not run
    (store unavailable) — bounded retry, never a presumed-complete send.
    """

    def __init__(self, reason: str, *, permanent: bool):
        super().__init__(reason)
        self.reason = reason
        self.permanent = permanent


def verify_album_group(post_store, source_id: int, grouped_id: int,
                       album, *, account_id=None):
    """FR-03 P0: verify a fetched media group against the CANONICAL
    composition stored in PostStore (posts.grouped_id + post_items).

    Both routing modes (legacy + topics) call this ONE helper before
    send_album(), so there is never a second, weaker implementation of the
    completeness rule. Returns ``(ordered_album, diagnostics)`` where the
    album is ordered by the STORED pos order. Raises AlbumIntegrityError
    when the group cannot be proven whole:

    - no PostStore / no canonical album  -> unknown composition, never an
      assumed-complete send;
    - an expected message id is missing  -> permanent, with the exact ids;
    - a fetched id is NOT in the canonical composition -> when every extra
      member carries media the store is RECONCILED with the current group
      (the source edited the album) and re-verified; otherwise permanent
      (foreign/mismatched grouped member);
    - an expected item has no media      -> permanent;
    - the canonical group exceeds the Telegram 10-item cap -> permanent.

    Duplicate fetched ids are safely de-duplicated BEFORE the comparison.
    """
    from .posts import PostStore  # noqa: F401 (typing/documentation only)
    fetched = [m for m in (album or []) if m is not None]
    seen: dict[int, object] = {}
    duplicates: list[int] = []
    for m in fetched:
        mid = int(getattr(m, "id", 0))
        if mid in seen:
            duplicates.append(mid)
            continue
        seen[mid] = m
    fetched_ids = sorted(seen)
    ctx = (f"source={source_id} grouped_id={grouped_id} "
           f"account={account_id} expected=? fetched={len(fetched_ids)}")
    if post_store is None:
        raise AlbumIntegrityError(
            "post library unavailable — album composition cannot be "
            "verified; refusing to send a presumed-complete group (FR-03)",
            permanent=False)
    try:
        canon = post_store.get_by_grouped_id(int(source_id), int(grouped_id))
    except Exception as exc:
        raise AlbumIntegrityError(
            f"canonical album lookup failed ({exc.__class__.__name__}); "
            "refusing to guess the composition (FR-03)",
            permanent=False) from None
    if canon is None or not canon.items:
        raise AlbumIntegrityError(
            f"no canonical album composition stored for group {grouped_id} "
            f"(source {source_id}); refusing to send an unverified group "
            f"(FR-03)", permanent=False)
    expected = [int(it["origin_msg_id"]) for it in canon.items]
    ctx = ctx.replace("expected=?", f"expected={len(expected)}")
    if len(expected) > 10:
        raise AlbumIntegrityError(
            f"canonical album group {grouped_id} has {len(expected)} items "
            f"({ctx}); Telegram allows at most 10 per media group; refusing "
            f"to send an over-cap album (FR-03)", permanent=True)
    missing = [mid for mid in expected if mid not in seen]
    if missing:
        raise AlbumIntegrityError(
            f"album group {grouped_id} incomplete: stored composition has "
            f"{len(expected)} items but only {len(fetched_ids)} are "
            f"available; missing message ids {missing} ({ctx}); refusing a "
            f"partial album (FR-03)", permanent=True)
    extra = [mid for mid in fetched_ids if mid not in set(expected)]
    reconciled = None
    if extra:
        # 3.15.2 (prod journal 23.12.2026, tasks 1298/1299): Telegram lets
        # the source EDIT a sent album — the fetched group can be a strict
        # SUPERSET of the stored composition. When every extra member
        # really carries media, reconcile the canonical store with the
        # idempotent capture_album() merge (same AtomicOp write path as
        # intake) and re-verify against the UPDATED composition. An extra
        # without media — or a failed merge — stays a permanent refusal.
        extras_ok = all(getattr(seen[mid], "media", None) is not None
                        for mid in extra)
        if extras_ok:
            try:
                post_store.capture_album(
                    source_id=int(source_id),
                    origin_chat=int(getattr(canon, "origin_chat", None)
                                    or source_id),
                    grouped_id=int(grouped_id),
                    messages=[seen[mid] for mid in fetched_ids],
                    account_id=account_id)
                canon2 = post_store.get_by_grouped_id(int(source_id),
                                                      int(grouped_id))
                expected2 = ([int(it["origin_msg_id"]) for it in canon2.items]
                             if canon2 is not None and canon2.items else [])
                if set(expected2) == set(fetched_ids):
                    reconciled = {"added": extra}
                    expected = expected2
                    extra = [mid for mid in fetched_ids
                             if mid not in set(expected)]
            except Exception:
                reconciled = None   # merge failed -> honest refusal below
    if extra:
        raise AlbumIntegrityError(
            f"album group {grouped_id} composition mismatch: fetched ids "
            f"{extra} are not part of the stored composition {expected} "
            f"({ctx}); refusing to send (FR-03)", permanent=True)
    if len(expected) > 10:
        raise AlbumIntegrityError(
            f"reconciled canonical album group {grouped_id} has "
            f"{len(expected)} items ({ctx}); Telegram allows at most 10 "
            f"per media group; refusing to send an over-cap album (FR-03)",
            permanent=True)
    no_media = [mid for mid in expected
                if getattr(seen[mid], "media", None) is None]
    if no_media:
        raise AlbumIntegrityError(
            f"album group {grouped_id} items without media: {no_media} "
            f"({ctx}); refusing to send an incomplete album (FR-03)",
            permanent=True)
    ordered = [seen[mid] for mid in expected]
    return ordered, {"expected": expected, "fetched": fetched_ids,
                     "duplicates": duplicates, "reconciled": reconciled}


class VideoProcessor:
    def __init__(self, *, resolver, is_sent, mark_sent, events, target_chat,
                 category_of, category_topic, category_name, source_info,
                 sink, topics_provider=None, post_store=None, frame_dir=None,
                 individual_albums=False, content_dup=None,
                 content_register=None):
        self.resolver = resolver
        self.is_sent = is_sent
        self.mark_sent = mark_sent
        # 3.27.19 content-fingerprint dedup (owner order 03.01). Both are
        # optional callables; when absent the dedup layer is simply OFF and
        # every historical path stays byte-for-byte unchanged.
        self.content_dup = content_dup
        self.content_register = content_register
        self.events = events
        self.target_chat = target_chat
        self.category_of = category_of          # source_id -> category_id|None
        self.category_topic = category_topic    # category_id -> topic_id
        self.category_name = category_name      # category_id -> name
        self.source_info = source_info          # source_id -> (title, username)|None
        self.sink = sink
        # FR-08 (3.10.0): optional callable -> (routing_mode, [Topic]). When it
        # returns mode=="topics" with >=1 enabled Topic, posts route through
        # Topics; otherwise (None or "legacy") the historical single-target path
        # below runs UNCHANGED.
        self.topics_provider = topics_provider
        # 3.13.0 T1.1: optional PostStore. When present, a post whose caption
        # the operator edited explicitly (caption_explicit=1) is delivered
        # with THAT caption (its own mode/template rendering) — the rules and
        # Topic policies never re-render it (FR-05.4). Absent/None: the
        # legacy rules path runs unchanged.
        self.post_store = post_store
        # 3.15.3: where generated video frames live. None disables the
        # frame-with-video album (the send falls back to the plain video).
        self.frame_dir = frame_dir
        # 3.27.15: Telegram shows an album caption ONLY under its first item,
        # so items 2..N look like «посты без текста» to the owner even though
        # every sibling carries the template in data (3.27.3). With this flag
        # ON the album is delivered as N separate posts — every one visibly
        # carries the owner's caption. Same number of API sends; only the
        # visual grouping is dropped.
        self.individual_albums = bool(individual_albums)

    async def _video_frame_path(self, client, msg, source_id: int):
        """3.15.3: best-effort preview frame for a SINGLE video send.

        The owner contract: a video is delivered as an album «кадр + видео»
        (the frame first, as a separate photo). Frame generation is strictly
        BEST-EFFORT — any failure (no ffmpeg, download error, corrupt file)
        returns None and the video is sent exactly as before. A generated
        frame is also persisted on the canonical post so list cards get a
        real thumbnail without a second download."""
        try:
            if not self.frame_dir or msg is None:
                return None
            # 3.15.4 BUGFIX: Telethon's Message.file wraps ONLY photo/document
            # — for a VIDEO message it is None, so the old extraction returned
            # no file_id and the frame was silently skipped on every send
            # (owner: «кадр к видео не генерируется»). Extract from the typed
            # media attributes; a None file_id is still FINE when the origin
            # message can be resolved (media_cache resolves via origin_chat +
            # origin_msg_id and only needs a non-empty target).
            file_id = None
            for attr in ("video", "animation", "document", "audio",
                         "voice", "photo"):
                m = getattr(msg, attr, None)
                if m is None:
                    continue
                if isinstance(m, (list, tuple)):
                    m = m[-1] if m else None
                if m is None:
                    continue
                cand = getattr(m, "file_id", None)
                if cand is None:
                    f = getattr(m, "file", None)
                    cand = getattr(f, "id", None)
                if cand is not None:
                    file_id = cand
                    break
            if file_id is None:
                f = getattr(getattr(msg, "file", None), "id", None)
                if f is not None:
                    file_id = f
            from pathlib import Path

            from app.core import frames, media_cache
            post = None
            try:
                if self.post_store is not None:
                    post = self.post_store.get_by_origin(source_id, int(msg.id))
            except Exception:
                post = None
            pid = int(post.id) if post is not None else int(msg.id)
            cache_dir = Path(self.frame_dir).parent / "media-cache"
            vpath = await media_cache.get_or_download(
                client, file_id, cache_dir, key=f"send-{source_id}-{msg.id}",
                media_type="video", origin_chat=getattr(msg, "chat_id", None),
                origin_msg_id=int(msg.id))
            if vpath is None:
                return None
            res = await asyncio.to_thread(
                frames.regenerate_frame, str(vpath),
                out_dir=str(self.frame_dir), post_id=pid)
            try:
                if self.post_store is not None and post is not None:
                    self.post_store.set_frame(post.id, str(res.path),
                                              source="auto")
            except Exception:
                pass  # a thumbnail side-benefit must never affect the send
            return res.path
        except Exception as exc:
            log.warning("frame for send unavailable (msg=%s): %s",
                        getattr(msg, "id", None), exc)
            return None

    def _explicit_post_caption(self, msg, source_id: int, category_id, ctx) -> str | None:
        """Return the operator's explicit caption for this message, or None.

        None means "no explicit caption" — the caller falls back to the
        rules/Topic-policy rendering (default behaviour, byte-for-byte).
        """
        if self.post_store is None:
            return None
        msg_id = getattr(msg, "id", None)
        if not msg_id:
            return None
        try:
            p = self.post_store.get_by_origin(source_id, int(msg_id))
        except Exception:
            return None
        if p is None or not getattr(p, "caption_explicit", 0):
            return None
        from app.core import post_render
        try:
            return post_render.render_post_caption(p, vars_=ctx).text
        except Exception:
            return None

    def _emit(self, etype, **kw):
        try:
            # 3.13.0 T7.1/T7.2: per-destination forum/topic identifiers are
            # carried in the event DETAIL as a bracketed token
            # "[dest_topic=<id>]" / "[dest_topic=<id>; forum=<fid>]" (the
            # events schema has no such columns; same 'no schema change'
            # principle as the post_id joins). The brackets make the token
            # matchable exactly (topic 1 never matches topic 12).
            forum = kw.pop("dest_forum", None)
            topic = kw.pop("dest_topic_id", None)
            if topic is not None or forum is not None:
                tag = "[dest_topic=" + str(topic)
                if forum is not None:
                    tag += "; forum=" + str(forum)
                tag += "]"
                existing = kw.get("detail") or ""
                kw["detail"] = (existing + " " + tag) if existing else tag
            self.events.record(etype, **kw)
        except Exception:
            pass

    async def _fetch(self, client, source_id: int, msg_id: int):
        try:
            return await client.get_messages(source_id, ids=msg_id)
        except Exception as exc:
            log.warning("get_messages failed source=%s/%s: %s", source_id, msg_id, exc)
            return None

    async def _fetch_album(self, client, source_id: int, grouped_id: int,
                           anchor: int):
        """Fetch one media group. Returns the items sorted by id, or ``None``
        when the FETCH ITSELF failed (the caller must not mistake a fetch
        error for «there is no album» — that used to silently downgrade an
        album to a single send = item loss, FR-03)."""
        lo = max(1, anchor - ALBUM_WINDOW)
        hi = anchor + ALBUM_WINDOW
        try:
            msgs = await client.get_messages(source_id, ids=range(lo, hi + 1))
        except Exception:
            return None
        out = [m for m in (msgs or []) if m is not None
               and getattr(m, "grouped_id", None) == grouped_id]
        out.sort(key=lambda m: m.id)
        return out

    async def process(self, client, queue, task) -> str:
        source_id = int(task["source_id"])
        msg_id = int(task["tg_msg_id"])
        category_id = self.category_of(source_id)

        if client is None:
            # 3.15.4 defensive: a missing client is NOT "message not found".
            # Failing permanently here would dead-letter live tasks during the
            # startup race (owner prod 24.12: tasks 1343/1344 lost that way).
            queue.fail(int(task["id"]), error="client not ready yet",
                       permanent=False)
            return "retry"

        msg = await self._fetch(client, source_id, msg_id)
        if msg is None:
            # queue.fail(permanent) is the single source of the lifecycle event
            # (video.dead_letter). We do NOT emit a second video.delivery_failed:
            # that would show one lost video twice in History and blur the
            # "permanently failed" signal. The reason ("message not found") is
            # already captured on the queue row's last_error.
            queue.fail(int(task["id"]), error="message not found", permanent=True)
            return "dead_letter"

        # FR-08 (3.10.0): opt-in Topic routing. Only when the operator sets
        # routing_mode="topics" with >=1 enabled Topic. Default falls through to
        # the historical single-target path below (unchanged).
        if self.topics_provider is not None:
            try:
                mode, topics = self.topics_provider()
            except Exception:
                mode, topics = "legacy", []
            if mode == "topics" and topics:
                return await self._process_topics(
                    client, queue, task, msg, source_id, category_id, topics)

        allowed, reason = self.resolver.evaluate_message(
            msg, source_id=source_id, category_id=category_id)
        if not allowed:
            queue.filtered(int(task["id"]), reason=reason)
            self._emit(Ev.VIDEO_FILTERED, source_id=source_id, tg_msg_id=msg_id,
                       source_title=self._title(source_id), queue_task_id=int(task["id"]),
                       status="filtered", detail=reason)
            return "filtered"
        # FR-06 (correctness pass): an active numeric filter that the LIVE
        # metadata cannot verify must NOT pass silently as "compatible".
        # Proven violation -> filtered above; unknown required condition ->
        # permanent dead-letter with the exact field; complete data -> normal.
        _gaps = rules.active_filter_gaps(
            self.resolver.effective(source_id, category_id),
            rules.classify_media(msg), rules.media_meta(msg))
        if _gaps:
            queue.fail(int(task["id"]),
                       error=("невозможно проверить активный фильтр: "
                              + ", ".join(_gaps)
                              + " — метаданные медиа отсутствуют; "
                                "автоотправка отклонена (FR-06)"),
                       permanent=True)
            return "failed"

        if self.is_sent(source_id, msg_id):
            queue.complete(int(task["id"]))
            self._emit(Ev.VIDEO_DUPLICATE, source_id=source_id, tg_msg_id=msg_id,
                       queue_task_id=int(task["id"]), status="duplicate")
            return "duplicate"

        topic_id = self.category_topic(category_id) if category_id else None
        if topic_id is None:
            queue.fail(int(task["id"]), error="no destination topic", permanent=True)
            return "failed"

        grouped_id = getattr(msg, "grouped_id", None)
        if grouped_id and task.get("grouped_id"):
            await asyncio.sleep(ALBUM_SETTLE)
            album = await self._fetch_album(client, source_id, int(grouped_id), msg_id)
            if album is None:
                # FR-03: the fetch failed — NEVER downgrade to a single send
                # (that silently drops every sibling). Retryable, bounded by
                # the queue's max_attempts -> dead_letter.
                queue.fail(int(task["id"]),
                           error="album fetch failed; single-send "
                                 "substitution refused (FR-03)",
                           permanent=False)
                return "retry_wait"
            # FR-03 P0: the fetched group must match the CANONICAL composition
            # stored in PostStore — a 2-of-3 fetch is NOT a complete album.
            try:
                album, _diag = verify_album_group(
                    self.post_store, source_id, int(grouped_id), album,
                    account_id=task.get("account_id"))
            except AlbumIntegrityError as exc:
                queue.fail(int(task["id"]), error=exc.reason,
                           permanent=exc.permanent)
                return "failed" if exc.permanent else "retry_wait"
            # FR-06: every element must pass the category file filters (the
            # same rule the route preview enforces — one album semantics).
            viol = self._album_item_violation(album, source_id, category_id)
            if viol is not None and viol[0] is not None:
                pos, mid, why = viol
                queue.fail(int(task["id"]),
                           error=(f"альбом: элемент №{pos}"
                                  f"{f' (сообщение {mid})' if mid else ''}: {why}"),
                           permanent=True)
                return "failed"
            if self.individual_albums:
                return await self._send_album_individual(
                    client, queue, task, msg, album,
                    source_id, category_id, topic_id)
            return await self._send_album(client, queue, task, msg, album,
                                          source_id, category_id, topic_id)
        return await self._send_single(client, queue, task, msg, source_id,
                                       category_id, topic_id)

    async def _process_topics(self, client, queue, task, msg, source_id,
                              category_id, topics) -> str:
        """FR-08 (3.10.0): route one post to its matching enabled Topics.

        The destination decision uses the SAME evaluate() the preview uses
        (app.core.topics.route_topics). Albums are sent intact to each matched
        destination (never per-file). A post may hit several Topics, but each
        concrete (chat, forum) destination receives it at most once; per-dest
        delivery is logged on the queue task so a retry never re-sends.
        """
        from app.core import topics as topics_mod
        tid = int(task["id"])
        # An album item is routed as type "album" so allow_album/allow_photo
        # policies behave the way the UI matrix promises (3.10.1 fix: before,
        # classify_media() returned the item's own type and a dedicated album
        # Topic could never match).
        _grouped = getattr(msg, "grouped_id", None)
        media_type = (rules.TYPE_ALBUM
                      if (_grouped and task.get("grouped_id"))
                      else rules.classify_media(msg))
        meta = rules.media_meta(msg)
        # FR-06 (correctness pass): the SAME unknown-required-filter rule as
        # the legacy path — an active numeric filter the live metadata cannot
        # verify never passes silently as compatible.
        _gaps = rules.active_filter_gaps(
            self.resolver.effective(source_id, category_id),
            rules.classify_media(msg), meta)
        if _gaps:
            queue.fail(int(task["id"]),
                       error=("невозможно проверить активный фильтр: "
                              + ", ".join(_gaps)
                              + " — метаданные медиа отсутствуют; "
                                "автоотправка отклонена (FR-06)"),
                       permanent=True)
            return "failed"
        text = getattr(msg, "text", "") or ""
        route = topics_mod.route_topics(topics, source_id, category_id,
                                        media_type, meta, text)
        dests = topics_mod.allowed_destinations(route)
        if not dests:
            rejected = sorted({r["reason"] for r in route if r.get("reason")})
            reason = "; ".join(rejected)[:300] if rejected else "нет сопоставленного топика"
            queue.filtered(tid, reason=reason)
            self._emit(Ev.VIDEO_FILTERED, source_id=source_id,
                       tg_msg_id=int(task["tg_msg_id"]),
                       source_title=self._title(source_id), queue_task_id=tid,
                       status="filtered", detail=reason)
            return "filtered"

        # Album: fetch the whole group once (sent intact to every destination).
        grouped_id = _grouped
        album = None
        if grouped_id and task.get("grouped_id"):
            await asyncio.sleep(ALBUM_SETTLE)
            album = await self._fetch_album(client, source_id, int(grouped_id),
                                            int(task["tg_msg_id"]))
            if album is None:
                # FR-03: fetch failure — never silently downgrade to a
                # per-item/single send (item loss).
                queue.fail(int(task["id"]),
                           error="album fetch failed; single-send "
                                 "substitution refused (FR-03)",
                           permanent=False)
                return "retry_wait"
            # FR-03 P0: THE SAME canonical-composition verification as the
            # legacy path (one helper, one rule): missing/extra/medialess/
            # over-cap groups are refused before send_album() with exact
            # diagnostics — never truncated, never sent as "whole".
            try:
                album, _diag = verify_album_group(
                    self.post_store, source_id, int(grouped_id), album,
                    account_id=task.get("account_id"))
            except AlbumIntegrityError as exc:
                queue.fail(int(task["id"]), error=exc.reason,
                           permanent=exc.permanent)
                return "failed" if exc.permanent else "retry_wait"
            # FR-06: the SAME per-element file-filter rule as legacy + preview.
            viol = self._album_item_violation(album, source_id, category_id)
            if viol is not None and viol[0] is not None:
                pos, mid, why = viol
                queue.fail(int(task["id"]),
                           error=(f"альбом: элемент №{pos}"
                                  f"{f' (сообщение {mid})' if mid else ''}: {why}"),
                           permanent=True)
                return "failed"
        # PREVIEW == SEND (3.10.1): the caption for each destination is
        # rendered with the policy of the Topic that matched THAT destination
        # (topics.preview_caption == rules.apply_caption, the same function the
        # per-Topic preview endpoint shows). The source-rule caption is kept
        # only as a fallback for destinations whose Topic row disappeared.
        ctx = self._caption_context(msg, source_id, category_id)
        original_text = text
        topic_by_id = {t.id: t for t in topics}
        fallback_caption = self._caption(msg, source_id, category_id)
        # 3.13.0 T1.1: an explicit post caption wins over per-Topic policies
        # (the operator edited THIS post's description on purpose).
        explicit_caption = self._explicit_post_caption(msg, source_id,
                                                       category_id, ctx)

        already = set(queue.get_delivered_dests(tid))
        _last_delivered_id = None  # 3.15.5: id of the LAST delivered message
        to_send = [d for d in dests
                   if queue._dest_key(d["chat_id"], d["topic_forum_id"]) not in already]
        if not to_send:
            # Every matched destination already got it (idempotent retry no-op).
            queue.complete(tid, destination=(dests[0]["chat_id"] or self.target_chat))
            return "succeeded"

        from app.core import post_render as _pr
        # FR-05: a caption longer than Telegram's MEDIA limit (1024) fails the
        # ENTIRE send. The topics render path (preview_caption/apply_caption)
        # has no limit of its own, so clamp defensively AT THE SEND BOUNDARY —
        # the same deterministic tail-keep rule as post_render. Text-only
        # sends keep the 4096 text limit.
        _has_media = bool(album) or bool(getattr(msg, "media", None))
        _cap_limit = (_pr.TG_MEDIA_CAPTION_LIMIT if _has_media
                      else _pr.TG_TEXT_LIMIT)

        queue.start_delivery(tid)
        # 3.27.20: the «кадр + видео» album pairing (3.15.3) is REMOVED — a
        # grouped pair hides the caption under its first element (owner:
        # «куча одиночных видео без подписи»). Frames are still generated
        # and persisted on the post for the Mini App card, but never sent
        # as a separate album member: every video ships as ONE captioned
        # post with its own Telegram-generated thumbnail.
        frame_path = None
        if not album and str(task.get("media_type") or "") in (
                "video", "video_note", "animation"):
            frame_path = await self._video_frame_path(client, msg, source_id)
        del frame_path  # 3.27.20: generation kept (Mini App frames), pairing removed
        for d in to_send:
            chat = d["chat_id"] or self.target_chat
            reply_to = d["topic_forum_id"]
            t = topic_by_id.get(d["topic_id"])
            if explicit_caption is not None:
                caption = explicit_caption
            elif t is not None:
                caption = topics_mod.preview_caption(t, original_text, vars_=ctx)
            else:
                caption = fallback_caption
            if caption and len(caption) > _cap_limit:
                log.warning("caption clamped to %d for msg=%s (Telegram limit)",
                            _cap_limit, task.get("tg_msg_id"))
                caption = caption[-_cap_limit:]
            try:
                _res = None
                if album:
                    # FR-03: the album was validated above (complete group,
                    # <=10 items, every item has media) — no filtering or
                    # truncation here; media is sent exactly as captured.
                    media = [m.media for m in album]
                    _res = await self.sink.send_album(chat, media, caption=caption,
                                              reply_to=reply_to)
                else:
                    # 3.27.20: never pair frame+video into a grouped album —
                    # the frame stays a Mini-App-only artifact (frame_path).
                    media = msg.media
                    if isinstance(media, list):
                        _res = await self.sink.send_album(chat, media,
                                                   caption=caption,
                                                   reply_to=reply_to)
                    else:
                        _res = await self.sink.send_file(chat, media, caption=caption,
                                                   reply_to=reply_to)
            except FloodWaitError as exc:
                queue.fail(tid, error=f"FloodWait {exc.seconds}",
                           dest_topic_id=d["topic_id"])
                return "retry_wait"
            except Exception as exc:
                if _ambiguous_send_error(exc):
                    log.warning("topic send to %s:%s unconfirmed (%s); "
                                "marking delivery_unknown (no blind re-send)",
                                chat, reply_to, exc)
                    queue.mark_unknown(
                        tid, reason=f"topic send unconfirmed "
                                    f"({chat}:{reply_to}): {str(exc)[:140]}",
                        dest_topic_id=d["topic_id"])
                    return "delivery_unknown"
                queue.fail(tid, error=str(exc)[:300],
                           dest_topic_id=d["topic_id"])
                return "retry_wait"
            already.add(queue._dest_key(d["chat_id"], d["topic_forum_id"]))
            queue.set_delivered_dests(tid, already)
            # 3.15.5: record the delivered message id(s) — without them the UI
            # has no «Опубликовано ↗» jump and caption edits cannot reach the
            # published message (owner: post #5009 had no link despite a
            # succeeded task).
            _ids = _sent_msg_ids(_res)
            if _ids:
                queue.set_delivered_msg_ids(tid, _ids)
                _last_delivered_id = _ids[0]
            # 3.13.0 T9.3: remember the LAST destination's forum topic so the
            # queue UI can name the Topic and click through to it.
            if d["topic_forum_id"] is not None:
                queue.set_topic(tid, d["topic_forum_id"])
            # 3.13.0 T7.2: per-destination delivery trace — the topic's
            # activity panel shows WHO got the post (and the delivered message
            # id when Telegram answered with one).
            self._emit(
                Ev.VIDEO_DELIVERED, source_id=source_id,
                tg_msg_id=int(task["tg_msg_id"]),
                source_title=self._title(source_id), queue_task_id=tid,
                dest_chat=chat, dest_forum=d["topic_forum_id"],
                dest_topic_id=d["topic_id"], status="delivered")

        self.mark_sent(source_id, int(task["tg_msg_id"]))
        queue.complete(tid, destination=(dests[0]["chat_id"] or self.target_chat),
                       delivered_msg_id=_last_delivered_id)
        self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                   tg_msg_id=int(task["tg_msg_id"]),
                   source_title=self._title(source_id), queue_task_id=tid,
                   dest_chat=dests[0]["chat_id"] or self.target_chat,
                   status="delivered",
                   detail=f"topics={len(dests)}" if len(dests) > 1 else None)
        return "succeeded"

    def _title(self, source_id: int) -> str | None:
        info = self.source_info(source_id)
        return info[0] if info else None

    def _caption_context(self, msg, source_id: int, category_id: int | None) -> dict:
        """Template variables shared by the legacy and the per-Topic caption
        renderers (same values the preview endpoints pass to preview_caption)."""
        info = self.source_info(source_id)
        title, username = (info if info else (None, None))
        now = msg.date
        date_str = now.strftime("%d.%m.%Y") if now else ""
        time_str = now.strftime("%H:%M") if now else ""
        cname = self.category_name(category_id) if category_id else ""
        link = f"https://t.me/{username}" if username else ""
        return rules.caption_vars(
            source_title=title or "", source_username=username or "",
            date=date_str, time=time_str,
            original_caption=getattr(msg, "text", "") or "",
            category=cname or "", source_link=link)

    def _caption(self, msg, source_id: int, category_id: int | None) -> str:
        ctx = self._caption_context(msg, source_id, category_id)
        explicit = self._explicit_post_caption(msg, source_id, category_id, ctx)
        if explicit is not None:
            caption = explicit
        else:
            cfg = self.resolver.effective(source_id, category_id)
            caption = rules.apply_caption(cfg, getattr(msg, "text", "") or "", ctx)
        # FR-05: the legacy path renders WITHOUT any length limit — a caption
        # over Telegram's 1024-char media limit fails the whole send. Clamp at
        # the boundary (same tail-keep rule as post_render); the explicit path
        # already went through post_render, the rules path did not.
        from app.core import post_render as _pr
        limit = _pr.TG_MEDIA_CAPTION_LIMIT
        if caption and len(caption) > limit:
            log.warning("caption clamped to %d (Telegram media caption limit)", limit)
            caption = caption[-limit:]
        return caption

    def _content_duplicate(self, msg):
        """3.27.19: registry row proving this file is already in the forum,
        or None. Never raises — a dedup failure must never block delivery."""
        if self.content_dup is None:
            return None
        try:
            fp = fingerprint_from_media(msg)
            if fp is None:
                return None
            return self.content_dup(fp)
        except Exception:
            return None

    def _register_content(self, msg, delivered_msg_id):
        if self.content_register is None:
            return
        try:
            fp = fingerprint_from_media(msg)
            if fp is None:
                return
            self.content_register(fp, delivered_msg_id)
        except Exception:
            pass  # registration must never affect a successful delivery

    async def _send_single(self, client, queue, task, msg, source_id,
                           category_id, topic_id) -> str:
        tid = int(task["id"])
        # 3.27.19: skip a video whose file is ALREADY in the forum (same
        # content reposted by another source channel or double-posted by
        # the source itself — owner order 03.01).
        _dup = self._content_duplicate(msg)
        if _dup is not None:
            queue.filtered(
                tid, reason=(f"дубликат контента: файл уже доставлен "
                             f"(dest msg {_dup.get('first_dm')})"))
            self._emit(Ev.VIDEO_DUPLICATE, source_id=source_id,
                       tg_msg_id=int(task["tg_msg_id"]),
                       queue_task_id=tid, status="duplicate",
                       detail=f"content_dup_of={_dup.get('first_dm')}")
            return "duplicate"
        caption = self._caption(msg, source_id, category_id)
        # 3.15.3: a single video is delivered as an album «кадр + видео» —
        # the generated frame goes FIRST as a separate photo. Best-effort:
        # any frame failure keeps the historical plain-video send.
        if (_FAST_FORWARD and getattr(msg, "media", None) is not None
                and callable(client)):
            ff = await self._forward_single(client, queue, task, msg,
                                            source_id, category_id, topic_id)
            if ff is not None:
                return ff
        media = msg.media
        # 3.27.20: NO «frame + video» pairing (3.15.3 removed) — a grouped
        # pair hides the caption under its first element and the owner reads
        # the video as «пост без подписи». The frame is still generated and
        # persisted on the post (Mini App card); the video ships alone with
        # its caption and Telegram's own thumbnail.
        if str(task.get("media_type") or "") in ("video", "video_note",
                                                 "animation"):
            await self._video_frame_path(client, msg, source_id)
        # Enter the `sending` phase; if we crash mid-send, recovery will move
        # this task to delivery_unknown instead of blindly re-sending.
        queue.start_delivery(tid)
        try:
            if isinstance(media, list):
                res = await self.sink.send_album(self.target_chat, media,
                                                 caption=caption,
                                                 reply_to=topic_id)
            else:
                res = await self.sink.send_file(self.target_chat, media,
                                                caption=caption,
                                                reply_to=topic_id)
        except FloodWaitError as exc:
            # queue.fail() emits the single video.retry event for this attempt;
            # we do not emit a second one (would double-count the retry in History).
            queue.fail(tid, error=f"FloodWait {exc.seconds}")
            return "retry_wait"
        except Exception as exc:
            # 3.13.0 T2.1: an AMBIGUOUS error (timeout / connection drop / 5xx)
            # cannot prove Telegram's verdict — the send may have gone through
            # and only the ack was lost. A blind retry_wait re-send duplicated
            # videos (the album path learned this in D-357-2); mark
            # delivery_unknown and let the operator confirm via verify-retry.
            if _ambiguous_send_error(exc):
                log.warning(
                    "single send unconfirmed (%s); marking delivery_unknown "
                    "(no blind re-send)", exc)
                queue.mark_unknown(tid, reason=f"send unconfirmed: "
                                    f"{str(exc)[:180]}")
                return "delivery_unknown"
            # A transient send error that PROVES no delivery (4xx RPC, etc.)
            # is a RETRY, not a delivery failure. queue.fail() emits the single
            # video.retry event; we do not emit video.delivery_failed here
            # (status retry_wait) — that made one transient attempt look like a
            # permanent failure in History.
            queue.fail(tid, error=str(exc)[:300])
            return "retry_wait"
        delivered_id = None
        if isinstance(res, list):
            delivered_id = getattr(res[-1], "id", None) if res else None
        else:
            delivered_id = getattr(res, "id", None)
        self.mark_sent(source_id, int(task["tg_msg_id"]))
        self._register_content(msg, delivered_id)
        queue.complete(tid, destination=self.target_chat,
                       delivered_msg_id=delivered_id)
        _legacy_ids = _sent_msg_ids(res)
        if _legacy_ids:
            queue.set_delivered_msg_ids(tid, _legacy_ids)
        # 3.27.3: a «frame + video» pair is an ALBUM — Telegram puts the
        # group caption on the FIRST message only; the sibling stayed with an
        # empty caption (owner: the template must be on ABSOLUTELY every post).
        # Apply the template to EVERY delivered message here, at the root.
        if caption and isinstance(res, list) and len(_legacy_ids) > 1:
            await self._edit_captions_every(_legacy_ids, caption)
        self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                   tg_msg_id=int(task["tg_msg_id"]),
                   source_title=self._title(source_id), queue_task_id=tid,
                   dest_chat=self.target_chat, status="delivered",
                   detail=f"dest_msg={delivered_id}" if delivered_id else None)
        return "succeeded"

    async def _forward_single(self, client, queue, task, msg, source_id,
                              category_id, topic_id=None) -> str | None:
        """3.26.0: ONE server-side forward + one caption edit.

        The historical path downloaded the whole video over MTProxy (~200
        KB/s: 10-50 min per 100-600 MB clip) and re-uploaded it — the queue
        backlog the owner kept hitting. ``forwardMessages`` is a Telegram
        internal copy: instant, zero transfer. The caption template still
        applies via ``edit_message`` on the delivered copy (best effort: if
        the destination forbids editing, the original caption stays and the
        delivery itself is NOT failed).

        Returns None when forwarding is not possible / failed TRANSIENTLY so
        the caller falls back to the upload path; ambiguous timeouts become
        delivery_unknown (never a blind re-send)."""
        tid = int(task["id"])
        caption = self._caption(msg, source_id, category_id)
        queue.start_delivery(tid)
        try:
            if topic_id is None:
                res = await client.forward_messages(
                    self.target_chat, int(msg.id), from_peer=source_id,
                    drop_author=True)
            else:
                # 3.26.0: forum destinations need the LOW-LEVEL request — the
                # high-level helper has no topic parameter; top_msg_id routes
                # the forwarded copy into the exact forum topic.
                from telethon.tl.functions.messages import ForwardMessagesRequest
                from telethon.utils import get_peer
                res = await client(ForwardMessagesRequest(
                    from_peer=source_id, id=[int(msg.id)],
                    to_peer=get_peer(self.target_chat),
                    drop_author=True, top_msg_id=int(topic_id)))
                # 3.26.1 (prod, minutes after 3.26.0: every forward logged
                # dest_msg=None — messages.forwardedMessages carries the
                # copies inside `updates`, NOT as a message list): pull the
                # Message objects out so the caption edit has its target.
                if not isinstance(res, (list, tuple)):
                    from telethon.tl import types as _tt
                    _found = []
                    for _u in (getattr(res, "updates", None) or []):
                        for _attr in ("message", "post_msg", "channel_post"):
                            _m = getattr(_u, _attr, None)
                            if isinstance(_m, _tt.Message):
                                _found.append(_m)
                    res = _found
        except FloodWaitError as exc:
            queue.fail(tid, error=f"FloodWait {exc.seconds}")
            return "retry_wait"
        except Exception as exc:
            if _ambiguous_send_error(exc):
                queue.mark_unknown(
                    tid, reason=f"forward unconfirmed: {str(exc)[:180]}")
                return "delivery_unknown"
            log.warning("fast-forward failed source=%s msg=%s (%s); "
                        "falling back to the upload path",
                        source_id, int(msg.id), str(exc)[:160])
            return None
        msgs = res if isinstance(res, (list, tuple)) else [res]
        delivered_id = None
        for m in reversed(msgs or []):
            did = getattr(m, "id", None)
            if did is not None:
                delivered_id = int(did)
                break
        if caption and delivered_id is not None:
            try:
                await self.sink.edit_caption(self.target_chat, delivered_id,
                                             caption)
            except Exception as exc:
                log.warning("forward delivered (msg=%s) but caption edit "
                            "failed (%s) — original caption kept",
                            delivered_id, str(exc)[:120])
        self.mark_sent(source_id, int(task["tg_msg_id"]))
        self._register_content(msg, delivered_id)
        queue.complete(tid, destination=self.target_chat,
                       delivered_msg_id=delivered_id)
        if delivered_id is not None:
            queue.set_delivered_msg_ids(tid, [delivered_id])
        self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                   tg_msg_id=int(task["tg_msg_id"]),
                   source_title=self._title(source_id), queue_task_id=tid,
                   dest_chat=self.target_chat, status="delivered",
                   detail=f"dest_msg={delivered_id} mode=forward")
        log.info("fast-forward delivered source=%s msg=%s -> dest_msg=%s "
                 "(zero download)", source_id, int(msg.id), delivered_id)
        return "succeeded"

    def _album_item_violation(self, album, source_id, category_id):
        """FR-06 album semantics (data-integrity pass): an album qualifies
        only if EVERY element passes the category's file filters. The SAME
        ``rules.album_item_violations()`` enforces in the route preview —
        one rule for both routing modes and both the preview and the send.
        Live metadata in exactly the send-path shape."""
        try:
            cfg = self.resolver.effective(source_id, category_id)
        except Exception:
            return None
        items = [dict(rules.media_meta(m),
                      msg_id=int(getattr(m, "id", 0) or 0)) for m in album]
        return rules.album_item_violations(cfg, items)

    async def _edit_captions_every(self, msg_ids, caption):
        """3.27.3: apply the caption template to every message of a delivered
        album. Best effort: an individual failure keeps the delivery (the
        after-the-fact chat-truth sweep is the safety net)."""
        for mid in msg_ids:
            try:
                await self.sink.edit_caption(self.target_chat, int(mid),
                                             caption)
            except Exception as exc:
                if "not modified" in str(exc).lower():
                    continue
                log.warning("album caption edit failed msg=%s (%s)",
                            mid, str(exc)[:100])

    async def _send_album(self, client, queue, task, anchor, album, source_id,
                          category_id, topic_id) -> str:
        tid = int(task["id"])
        caption = self._caption(anchor, source_id, category_id)
        # FR-03: NO silent truncation/filtering. An over-cap or partially
        # missing group is a permanent dead_letter with diagnostics — an
        # incomplete album is never presented as a whole delivery, and no
        # automatic retry can repair a corrupt group.
        _missing = [int(m.id) for m in album
                    if getattr(m, "media", None) is None]
        if len(album) > 10 or _missing:
            queue.fail(tid,
                       error=(f"album has {len(album)} items"
                              + (f", missing media in {len(_missing)}"
                                 if _missing else "")
                              + "; Telegram allows at most 10 per media "
                                "group; refusing an incomplete or over-cap "
                                "album (FR-03)"),
                       permanent=True)
            return "failed"
        media = [m.media for m in album]
        # 3.27.19: a grouped album is atomic — skip ONLY when every element
        # is already in the forum (a mixed album ships intact; partial
        # albums would break FR-03 completeness semantics).
        if self.content_dup is not None:
            try:
                _hits = [self._content_duplicate(m) for m in album]
                if _hits and all(h is not None for h in _hits):
                    queue.filtered(
                        tid, reason=("дубликат контента: альбом уже "
                                     f"доставлен (dest msg {_hits[0].get('first_dm')})"))
                    self._emit(Ev.VIDEO_DUPLICATE, source_id=source_id,
                               tg_msg_id=int(task["tg_msg_id"]),
                               queue_task_id=tid, status="duplicate",
                               detail="grouped album: all items already in forum")
                    return "duplicate"
            except Exception:
                pass  # dedup failure never blocks a delivery
        queue.start_delivery(tid)
        try:
            _res = await self.sink.send_album(self.target_chat, media,
                                              caption=caption, reply_to=topic_id)
            _al_ids_pre = _sent_msg_ids(_res)
            for _i, m in enumerate(album):
                self.mark_sent(source_id, int(m.id))
                self._register_content(
                    m, _al_ids_pre[_i] if _i < len(_al_ids_pre) else None)
            _al_ids = _sent_msg_ids(_res)
            queue.complete(tid, destination=self.target_chat,
                           delivered_msg_id=_al_ids[-1] if _al_ids else None)
            if _al_ids:
                queue.set_delivered_msg_ids(tid, _al_ids)
            # 3.27.3: same as the single «frame + video» path — an uploaded
            # album carries the group caption on the first message only; the
            # owner's template must land on EVERY sibling.
            if caption and len(_al_ids) > 1:
                await self._edit_captions_every(_al_ids, caption)
            self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                       tg_msg_id=int(task["tg_msg_id"]), queue_task_id=tid,
                       dest_chat=self.target_chat, status="delivered",
                       detail=f"album of {len(album)}")
            return "succeeded"
        except FloodWaitError as exc:
            # FloodWait = the request was REJECTED before delivery (safe to
            # retry; nothing was sent). queue.fail() emits the single retry event.
            queue.fail(tid, error=f"FloodWait {exc.seconds}")
            return "retry_wait"
        except Exception as exc:
            # D-357-2: an album send is ONE atomic SendMultiMediaRequest. On a
            # failure we CANNOT prove whether Telegram committed the batch (a
            # timeout/crash can mean the album WAS delivered but the ack was
            # lost). The old code blindly fell back to _send_single(anchor),
            # which RE-SENT the anchor -> a duplicate in the destination.
            # Instead of a blind re-send, record an honest `delivery_unknown`:
            # the operator can confirm the destination and explicitly
            # verify_and_retry. claim() never auto-reclaims delivery_unknown,
            # so there is no blind re-send and no infinite retry.
            log.warning("album send failed (%s); marking delivery_unknown "
                        "(no blind re-send)", exc)
            queue.mark_unknown(tid, reason=f"album send unconfirmed: {str(exc)[:180]}")
            return "delivery_unknown"

    async def _send_album_individual(self, client, queue, task, anchor,
                                     album, source_id, category_id,
                                     topic_id) -> str:
        """3.27.15: deliver every album element as its OWN post.

        Telegram renders an album caption only under the first item — the
        owner reads items 2..N as «посты без текста» even though every
        sibling carries the template (3.27.3). Sending N separate messages
        makes the caption visible on EVERY post. The same fetch/verify/
        filter guarantees as the grouped path run before this; sends are
        retry-safe via mark_sent/is_sent so a FloodWait halfway through
        never duplicates the items already delivered.
        """
        tid = int(task["id"])
        caption = self._caption(anchor, source_id, category_id)
        _missing = [int(m.id) for m in album
                    if getattr(m, "media", None) is None]
        if len(album) > 10 or _missing:
            queue.fail(tid,
                       error=(f"album has {len(album)} items"
                              + (f", missing media in {len(_missing)}"
                                 if _missing else "")
                              + "; refusing an incomplete or over-cap "
                                "album (FR-03)"),
                       permanent=True)
            return "failed"
        queue.start_delivery(tid)
        delivered: list[int] = []
        _skipped_dup = 0
        try:
            for m in album:
                if self.is_sent(source_id, int(m.id)):
                    continue  # a previous attempt already delivered it
                # 3.27.19: element-level content dedup — a reposted video
                # from another source is skipped, the NEW siblings still ship.
                if self._content_duplicate(m) is not None:
                    _skipped_dup += 1
                    self.mark_sent(source_id, int(m.id))
                    continue
                _r = await self.sink.send_file(
                    self.target_chat, m.media, caption=caption,
                    reply_to=topic_id)
                _mid = getattr(_r, "id", None)
                if _mid is not None:
                    delivered.append(int(_mid))
                self.mark_sent(source_id, int(m.id))
                self._register_content(m, _mid)
                await asyncio.sleep(INDIVIDUAL_ALBUM_GAP_S)
        except FloodWaitError:
            # Only the un-sent remainder is retried (is_sent guard above).
            queue.fail(tid, error="FloodWait (individual album partial)")
            return "retry_wait"
        except Exception as exc:
            log.warning("individual album send failed after %d/%d "
                        "(%s); marking delivery_unknown", len(delivered),
                        len(album), exc)
            queue.mark_unknown(
                tid, reason=f"individual album partial ({len(delivered)}"
                            f"/{len(album)}): {str(exc)[:120]}")
            return "delivery_unknown"
        if delivered:
            queue.set_delivered_msg_ids(tid, delivered)
        if not delivered:
            # every element was already in the forum (3.27.19)
            queue.filtered(
                tid, reason=f"дубликат контента: альбом {_skipped_dup}/"
                            f"{len(album)} уже доставлен")
            self._emit(Ev.VIDEO_DUPLICATE, source_id=source_id,
                       tg_msg_id=int(task["tg_msg_id"]),
                       queue_task_id=tid, status="duplicate",
                       detail="individual album: all items already in forum")
            return "duplicate"
        queue.complete(tid, destination=self.target_chat,
                       delivered_msg_id=delivered[-1] if delivered else None)
        self._emit(Ev.VIDEO_DELIVERED, source_id=source_id,
                   tg_msg_id=int(task["tg_msg_id"]), queue_task_id=tid,
                   dest_chat=self.target_chat, status="delivered",
                   detail=f"individual album of {len(album)}")
        return "succeeded"
