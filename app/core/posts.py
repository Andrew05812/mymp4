"""Unified content model: posts.

A `post` is a single, self-contained content object (one photo, one video,
one photo-album, a document, a link or a text message) observed from a source.
It is deliberately separate from the delivery `queue` (which only tracks
"deliver this to a topic") and from `sources` (which track where content
comes from). This split is what lets a future auto-publish module read prepared
content without touching the source/queue machinery.

A Telegram media *group* (album) is captured as ONE post (`kind='album'`)
whose members are stored in `post_items` in message-id order, with the group's
caption preserved. Receiving the same message again is a no-op (dedup on
`(source_id, origin_msg_id)` plus the existing `sent` table downstream).

This module is pure over a sqlite connection: no Telegram I/O, so it is fully
unit-testable with fake message objects.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.tx import AtomicOp

# Post kinds (the content-type vocabulary the UI filters on).
KIND_PHOTO = "photo"
KIND_VIDEO = "video"
KIND_ALBUM = "album"
KIND_DOCUMENT = "document"
KIND_LINK = "link"
KIND_TEXT = "text"
KINDS = (KIND_PHOTO, KIND_VIDEO, KIND_ALBUM, KIND_DOCUMENT, KIND_LINK, KIND_TEXT)

# Media-type vocabulary (primary media on a single message).
MEDIA_VIDEO = "video"
MEDIA_PHOTO = "photo"
MEDIA_DOCUMENT = "document"
MEDIA_VIDEO_NOTE = "video_note"
MEDIA_ANIMATION = "animation"
MEDIA_NONE = "none"


def classify(message: Any, *, is_album: bool = False) -> tuple[str, str]:
    """Return (kind, media_type) for a Telethon message object.

    Pure and tolerant of minimal/fake message objects: it only reads the
    attribute presence, the same way `forward.is_video_message` does.
    """
    if is_album:
        return KIND_ALBUM, MEDIA_PHOTO  # album primary media is the first item
    video = getattr(message, "video", None)
    gif = getattr(message, "gif", None)
    vnote = getattr(message, "video_note", None)
    photo = getattr(message, "photo", None)
    document = getattr(message, "document", None)
    animation = getattr(message, "animation", None)
    text = (getattr(message, "text", None) or "").strip()

    if video and not gif and not vnote:
        return KIND_VIDEO, MEDIA_VIDEO
    if vnote:
        return KIND_VIDEO, MEDIA_VIDEO_NOTE
    if gif or animation:
        return KIND_DOCUMENT, MEDIA_ANIMATION
    if photo:
        return KIND_PHOTO, MEDIA_PHOTO
    if document:
        return KIND_DOCUMENT, MEDIA_DOCUMENT
    if text:
        # A bare URL (possibly with a bit of surrounding text) is a link post.
        if _is_link(text):
            return KIND_LINK, MEDIA_NONE
        return KIND_TEXT, MEDIA_NONE
    return KIND_TEXT, MEDIA_NONE


def _is_link(text: str) -> bool:
    import re
    t = text.strip()
    return bool(re.search(r"https?://", t)) and len(t) < 512


def norm_search_text(text: str | None) -> str:
    """Unicode-aware normalization for search fields (3.12.0).

    SQLite's ``lower()``/``LIKE`` case-folding is ASCII-only, so a Cyrillic
    uppercase query ("СКИДЫВАЕ") never matched a lowercase caption. We store
    normalized columns instead: Python ``str.lower()`` (full Unicode) plus
    whitespace collapsing, so "  Word  " and "word" behave the same. Empty
    and NULL inputs normalize to "" (never None -- the columns must be
    plain strings so LIKE never sees NULL).
    """
    if not text:
        return ""
    return " ".join(str(text).lower().split())


def normalize_query(q: str) -> str:
    """Normalize a user search query the same way the indexed columns are
    stored (lowercase + collapsed whitespace). Returns "" when nothing is
    left to search for (whitespace-only input -> "no search")."""
    return norm_search_text(q)


def _file_names_of(items: list[dict]) -> str:
    """Normalized, space-joined file names of a post's items (search field)."""
    parts = [norm_search_text(it.get("file_name")) for it in items]
    return " ".join(p for p in parts if p)


def extract_media(message: Any) -> tuple[str | None, str | None, int | None]:
    """Extract Telegram download metadata from a message's media.

    Returns (file_id, file_name, file_size). `file_id` is the stable Telegram
    identifier that lets the Mini App download the real asset later (so we can
    show an actual thumbnail / file, not a decorative icon). `file_name` and
    `file_size` are only set for documents. Tolerant of minimal/fake messages.
    """
    file_id: str | None = None
    file_name: str | None = None
    file_size: int | None = None
    for attr in ("photo", "video", "document"):
        media = getattr(message, attr, None)
        if media is None:
            continue
        fid = getattr(media, "id", None)
        if fid is not None:
            file_id = str(fid)
        try:
            file_size = int(getattr(media, "size", 0) or 0) or None
        except (TypeError, ValueError):
            file_size = None
        break
    doc = getattr(message, "document", None)
    if doc is not None:
        name = getattr(doc, "file_name", None)
        if name:
            file_name = str(name)
        try:
            file_size = int(getattr(doc, "size", 0) or 0) or file_size
        except (TypeError, ValueError):
            pass
    return file_id, file_name, file_size


def _media_meta(message) -> dict:
    from .rules import media_meta
    return media_meta(message)


def _meta_blob(anchor, items=None) -> str:
    """FR-06: the REAL capture-time metadata as JSON. ``anchor`` is the message
    the send path routes on; ``items`` (albums only) records EVERY element's
    metadata so the route preview can honestly check each one."""
    from .rules import media_meta
    blob = {"anchor": media_meta(anchor),
            "items": [dict(media_meta(m),
                           msg_id=int(getattr(m, "id", 0) or 0))
                      for m in (items if items is not None else [anchor])]}
    return json.dumps(blob, ensure_ascii=False)


def _parse_meta(r) -> dict | None:
    try:
        raw = r["meta_json"]  # KeyError/IndexError on pre-v16 shapes
    except Exception:
        raw = None
    if not raw:
        return None
    try:
        blob = json.loads(raw)
        return blob if isinstance(blob, dict) else None
    except (TypeError, ValueError):
        return None


@dataclass
class Post:
    id: int
    source_id: int
    account_id: int | None
    origin_chat: int
    origin_msg_id: int
    grouped_id: int | None
    kind: str
    media_type: str
    caption: str | None
    caption_mode: str
    caption_template: str | None
    frame_path: str | None
    frame_source: str
    ts: float
    deleted_at: float | None
    items: list[dict] = field(default_factory=list)
    # 3.13.0 T1.1: the operator edited this caption explicitly (auto-send must
    # deliver it as-is, never re-rendered by the rules). 0 = legacy rules.
    caption_explicit: int = 0
    # The capture-time original caption — preserved across edits so the
    # editor's "Оригинал" always restores the real original text.
    caption_original: str | None = None
    # FR-06 (data-integrity pass): REAL capture-time media metadata
    # (rules.media_meta shape) so the route preview and parity checks use the
    # SAME metadata the send path saw. None for rows captured before schema
    # v16 -> honest "unknown" verdicts, never a presumed-compatible pass.
    meta: dict | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id, "source_id": self.source_id, "account_id": self.account_id,
            "origin_chat": self.origin_chat, "origin_msg_id": self.origin_msg_id,
            "grouped_id": self.grouped_id, "kind": self.kind, "media_type": self.media_type,
            "caption": self.caption, "caption_mode": self.caption_mode,
            "caption_template": self.caption_template,
            "caption_explicit": self.caption_explicit,
            "caption_original": self.caption_original,
            "frame_path": self.frame_path,
            "frame_source": self.frame_source, "ts": self.ts, "deleted_at": self.deleted_at,
            "items": list(self.items),
        }


class PostStore:
    """Repository for posts over a single sqlite connection."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self.conn.row_factory = conn.row_factory if conn.row_factory else None

    # -- capture -----------------------------------------------------------
    def capture_single(self, *, source_id: int, origin_chat: int, origin_msg_id: int,
                       message, account_id: int | None = None,
                       grouped_id: int | None = None) -> Post:
        """Create (or return the existing) post for one non-album message."""
        kind, media = classify(message)
        caption = getattr(message, "text", None)
        ts = time.time()
        # 3.12.0: store the searchable (normalized) fields WITH the row so
        # every write path keeps the search index consistent (no triggers).
        file_id, file_name, file_size = extract_media(message)
        self.conn.execute(
            """INSERT OR IGNORE INTO posts
               (source_id, account_id, origin_chat, origin_msg_id, grouped_id,
                kind, media_type, caption, caption_mode, frame_source, ts,
                caption_l, file_names_l, caption_original, meta_json)
               VALUES (?,?,?,?,?,?,?,?,'keep','none',?,?,?,?,?)
               ON CONFLICT(source_id, origin_msg_id) DO NOTHING""",
            (source_id, account_id, origin_chat, origin_msg_id, grouped_id,
             kind, media, caption, ts,
             norm_search_text(caption), norm_search_text(file_name),
             caption, _meta_blob(message)),
        )
        # Store the real media metadata as a single item so the Mini App can
        # show the actual asset (thumbnail / file), not a decorative icon.
        self.conn.execute(
            """INSERT OR IGNORE INTO post_items
               (post_id, pos, origin_msg_id, media_type, file_id, file_name, file_size)
               SELECT id, 1, ?, ?, ?, ?, ? FROM posts
               WHERE source_id=? AND origin_msg_id=? AND id IN
                 (SELECT id FROM posts WHERE source_id=? AND origin_msg_id=?)""",
            (origin_msg_id, media, file_id, file_name, file_size,
             source_id, origin_msg_id, source_id, origin_msg_id),
        )
        self.conn.commit()
        row = self._row(source_id, origin_msg_id)
        return row

    def capture_album(self, *, source_id: int, origin_chat: int, grouped_id: int,
                      messages: list, account_id: int | None = None) -> Post:
        """Capture a full media group as ONE album post, in message-id order.

        `messages` are the grouped messages (all sharing `grouped_id`). Order is
        preserved by ascending `id`. The group's caption is taken from the first
        message that has one.
        """
        msgs = [m for m in messages if m is not None]
        if not msgs:
            raise ValueError("cannot capture an empty album")
        msgs.sort(key=lambda m: int(getattr(m, "id", 0)))
        anchor_msg_id = int(getattr(msgs[0], "id", 0))
        caption = next((getattr(m, "text", None) for m in msgs if getattr(m, "text", None)), None)
        ts = time.time()
        # 3.12.0: searchable fields (normalized caption + all item file names)
        # are written together with the row.
        item_names = _file_names_of(
            [{"file_name": extract_media(m)[1]} for m in msgs])
        # P0 (transaction ownership): the ENTIRE write path of this operation
        # — post insert-or-locate, post_items merge, position renumbering,
        # file_names_l refresh and the meta_json rebuild — runs inside ONE
        # savepoint (AtomicOp). It never calls a global commit()/rollback():
        #   - no outer transaction  -> the top-level RELEASE commits exactly
        #     this operation (the old commit() semantics);
        #   - inside a CALLER's open transaction -> the savepoint nests:
        #     RELEASE leaves the caller's transaction OPEN (the caller owns
        #     the commit), a failure rolls back to OUR savepoint only — the
        #     caller's pending work is neither committed nor destroyed.
        # This closes the smuggling path where PostCapture._flush_album's
        # IntakeErrorStore.record() used to commit this connection.
        with AtomicOp(self.conn, "tgv_capture_album"):
            post_id = self._capture_album_write(
                source_id=source_id, grouped_id=grouped_id,
                origin_chat=origin_chat, anchor_msg_id=anchor_msg_id,
                caption=caption, ts=ts, item_names=item_names,
                account_id=account_id, msgs=msgs)
        return self.get(post_id)

    def _capture_album_write(self, *, source_id: int, grouped_id: int,
                             origin_chat: int, anchor_msg_id: int,
                             caption, ts: float, item_names,
                             account_id, msgs: list) -> int:
        """The write path of capture_album — ONE atomic unit, run inside the
        caller's SAVEPOINT. Never commits; returns the canonical post id.

        # 3.13.0 T3.1: one album post PER GROUP, keyed canonically.
        # A later flush can be PARTIAL (a late sibling after the settling
        # window opens a new buffer) and its first message may not be the
        # first-seen anchor. Keying the post on "this batch's first message"
        # fragmented the album into several one-item posts. So: if an album
        # post for this (source, group) already exists, it is canonical —
        # merge into it and keep its row (anchor, caption, ts). Otherwise
        # create the post with this batch's anchor.
        """
        existing = self.conn.execute(
            """SELECT id FROM posts WHERE source_id=? AND grouped_id=?
               AND kind='album' ORDER BY origin_msg_id LIMIT 1""",
            (source_id, grouped_id)).fetchone()
        if existing is not None:
            post_id = int(existing[0])
        else:
            self.conn.execute(
                """INSERT OR IGNORE INTO posts
                   (source_id, account_id, origin_chat, origin_msg_id, grouped_id,
                    kind, media_type, caption, caption_mode, frame_source, ts,
                    caption_l, file_names_l, caption_original, meta_json)
                   VALUES (?,?,?,?,?,'album','photo',?,'keep','none',?,?,?,?,?)""",
                (source_id, account_id, origin_chat, anchor_msg_id, grouped_id,
                 caption, ts, norm_search_text(caption), item_names, caption,
                 _meta_blob(msgs[0], items=msgs)),
            )
            post_id = int(self.conn.execute(
                "SELECT id FROM posts WHERE source_id=? AND origin_msg_id=?",
                (source_id, anchor_msg_id)).fetchone()[0])
        # MERGE members, do not DELETE + reinsert (a partial flush must not
        # wipe the already-captured elements — silent data loss). Existing
        # rows are kept (metadata refreshed in place), new ones inserted, then
        # all positions are renumbered contiguously in ascending message-id
        # order.
        for m in msgs:
            _k, mtype = classify(m)
            file_id, file_name, file_size = extract_media(m)
            self.conn.execute(
                """INSERT INTO post_items
                   (post_id, pos, origin_msg_id, media_type, file_id, file_name, file_size)
                   VALUES (?,0,?,?,?,?,?)
                   ON CONFLICT(post_id, origin_msg_id) DO UPDATE SET
                     media_type=excluded.media_type,
                     file_id=excluded.file_id,
                     file_name=excluded.file_name,
                     file_size=excluded.file_size""",
                (post_id, int(getattr(m, "id", 0)), mtype,
                 file_id, file_name, file_size),
            )
        self.conn.execute(
            """UPDATE post_items SET pos = (
                   SELECT COUNT(*) FROM post_items p2
                   WHERE p2.post_id = post_items.post_id
                     AND p2.origin_msg_id <= post_items.origin_msg_id)
               WHERE post_id = ?""", (post_id,))
        # Refresh the searchable file-name index with the MERGED item set —
        # the posts insert above is INSERT OR IGNORE, so without this a later
        # (partial) flush would leave the late items' names out of search.
        all_names = [{"file_name": r[0]} for r in self.conn.execute(
            "SELECT file_name FROM post_items WHERE post_id=? "
            "ORDER BY origin_msg_id", (post_id,))]
        self.conn.execute(
            "UPDATE posts SET file_names_l=? WHERE id=?",
            (_file_names_of(all_names), post_id))
        # FR-06 (correctness pass): meta_json MUST describe the FULL canonical
        # composition — every post_items element — not just the batch that
        # happened to create the row. A late partial flush used to leave
        # meta_json.items missing the late siblings, so the route preview
        # could not see a forbidden element the send path would refuse.
        # Rebuilt from the MERGED state; any failure here unwinds the whole
        # SAVEPOINT (no partial post) via the caller.
        self._rebuild_meta_json(post_id, msgs)
        return post_id

    def _rebuild_meta_json(self, post_id: int, batch_msgs: list) -> None:
        """Rebuild posts.meta_json from the FULL post_items composition.

        - previously stored item metadata is kept (a late partial batch must
          never erase it); the current batch's metadata refreshes/extends it;
        - dedup by msg_id; item order matches post_items.pos (msg-id order);
        - the ANCHOR is the posts-row origin_msg_id, never «the first message
          of this batch» (a late batch's smallest id is not the canonical
          anchor). If the anchor's own metadata cannot be recovered,
          anchor=None — an honest unknown, never someone else's metadata.
        """
        row = self.conn.execute(
            "SELECT origin_msg_id, meta_json FROM posts WHERE id=?",
            (post_id,)).fetchone()
        if row is None:
            raise sqlite3.OperationalError(f"post {post_id} vanished")
        anchor_canon = int(row["origin_msg_id"])
        stored = _parse_meta(row)
        merged: dict[int, dict] = {}
        for it in ((stored or {}).get("items") or []):
            if isinstance(it, dict) and it.get("msg_id") is not None:
                merged[int(it["msg_id"])] = dict(it)
        for m in batch_msgs:
            mid_ = int(getattr(m, "id", 0) or 0)
            blob = _media_meta(m)
            blob["msg_id"] = mid_
            merged[mid_] = blob
        items_out = []
        for r2 in self.conn.execute(
                "SELECT origin_msg_id, media_type, file_name, file_size "
                "FROM post_items WHERE post_id=? ORDER BY pos", (post_id,)):
            mid2 = int(r2["origin_msg_id"])
            meta_i = merged.get(mid2)
            if meta_i is None:
                # An item whose metadata was never seen (cannot happen for a
                # v16-captured album, but stay honest instead of guessing):
                # only the stored item fields are known — mark it unknown.
                meta_i = {"duration": None, "size": r2["file_size"],
                          "width": None, "height": None,
                          "file_name": r2["file_name"], "mime": None,
                          "msg_id": mid2, "media_type": r2["media_type"],
                          "unknown": True}
            items_out.append(meta_i)
        anchor_entry = merged.get(anchor_canon)
        if anchor_entry is not None and anchor_entry.get("unknown"):
            anchor_meta = None  # not reliably recoverable -> honest unknown
        elif anchor_entry is not None:
            anchor_meta = {k: v for k, v in anchor_entry.items()
                           if k != "msg_id"}
        else:
            anchor_meta = None
        blob = {"anchor": anchor_meta, "items": items_out}
        self.conn.execute(
            "UPDATE posts SET meta_json=? WHERE id=?",
            (json.dumps(blob, ensure_ascii=False), post_id))

    # -- read --------------------------------------------------------------
    def _row(self, source_id: int, origin_msg_id: int) -> Post | None:
        r = self.conn.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM post_items pi
                            WHERE pi.post_id=p.id) AS nitems
               FROM posts p WHERE p.source_id=? AND p.origin_msg_id=?""",
            (source_id, origin_msg_id),
        ).fetchone()
        # None-safe: callers (queue/history enrichment, explicit-caption
        # lookup) must degrade to "no post" for origin coordinates without a
        # captured post row (e.g. legacy queue tasks) — not crash.
        return self._hydrate(r) if r is not None else None

    def get(self, post_id: int) -> Post | None:
        r = self.conn.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM post_items pi
                            WHERE pi.post_id=p.id) AS nitems
               FROM posts p WHERE p.id=?""", (post_id,)).fetchone()
        return self._hydrate(r) if r else None

    def get_by_origin(self, source_id: int, origin_msg_id: int) -> Post | None:
        """Look up a post by its origin Telegram coordinates.

        3.13.0 FR-01/FR-02: queue rows carry (source_id, tg_msg_id) but
        queue.post_id was never populated by enqueue(), so queue/history
        navigation resolves the post through its origin coordinates.
        """
        return self._row(source_id, origin_msg_id)

    def get_by_grouped_id(self, source_id: int, grouped_id: int) -> Post | None:
        """The canonical album post for a media group (FR-03 P0).

        capture_album() keys album posts canonically on (source_id,
        grouped_id); this lookup returns that post WITH its hydrated,
        pos-ordered items so the send paths can verify the fetched group
        against the STORED composition instead of trusting whatever
        Telegram returns at send time. Returns None when no canonical
        album exists for the group.
        """
        r = self.conn.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM post_items pi
                            WHERE pi.post_id=p.id) AS nitems
               FROM posts p
               WHERE p.source_id=? AND p.grouped_id=? AND p.kind='album'
               ORDER BY p.origin_msg_id LIMIT 1""",
            (source_id, grouped_id)).fetchone()
        return self._hydrate(r) if r else None

    def _hydrate(self, r, items=None) -> Post:
        # 3.13.0: the v13 columns are guaranteed present (created by the
        # migration on every connection), so the per-row `in r.keys()`
        # membership checks are dead weight (sqlite3.Row.keys() is a fresh
        # tuple call) — drop them.
        if items is None:
            items = list(self.conn.execute(
                "SELECT pos, origin_msg_id, media_type, file_ref, file_id, file_name, file_size "
                "FROM post_items WHERE post_id=? ORDER BY pos", (r["id"],)))
        item_dicts = [
            {"pos": it["pos"], "origin_msg_id": it["origin_msg_id"],
             "media_type": it["media_type"], "file_ref": it["file_ref"],
             "file_id": it["file_id"], "file_name": it["file_name"],
             "file_size": it["file_size"]}
            for it in items
        ]
        return Post(
            id=r["id"], source_id=r["source_id"], account_id=r["account_id"],
            origin_chat=r["origin_chat"], origin_msg_id=r["origin_msg_id"],
            grouped_id=r["grouped_id"], kind=r["kind"], media_type=r["media_type"],
            caption=r["caption"], caption_mode=r["caption_mode"] or "keep",
            caption_template=r["caption_template"],
            caption_explicit=int(r["caption_explicit"] or 0),
            caption_original=r["caption_original"],
            frame_path=r["frame_path"],
            frame_source=r["frame_source"] or "none", ts=r["ts"],
            deleted_at=r["deleted_at"], items=item_dicts,
            meta=_parse_meta(r),
        )

    def _hydrate_many(self, rows) -> list[Post]:
        """Hydrate a page of posts with ONE items-query (IN) instead of one query
        per post (3.8.0 perf: removes the N+1 on the history tab)."""
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        item_rows = self.conn.execute(
            "SELECT post_id, pos, origin_msg_id, media_type, file_ref, file_id, "
            "file_name, file_size FROM post_items WHERE post_id IN (" + marks + ") "
            "ORDER BY post_id, pos", ids).fetchall()
        by_post: dict[int, list] = {}
        for it in item_rows:
            by_post.setdefault(it["post_id"], []).append(it)
        return [self._hydrate(r, by_post.get(r["id"], [])) for r in rows]

    def _where_posts(self, *, source_id: int | None, kind: str | None,
                     q: str | None, include_deleted: bool = False,
                     published_only: bool = False):
        """Shared WHERE builder for list + count so the two can never diverge
        (this is the 3.8.0/\u00a78.1 fix: the count must respect the same filters
        -- including the text/numeric `q` -- as the page it counts).

        3.12.0 search semantics (full partial matching with ranking):
        - text: normalized columns (``caption_l``, ``file_names_l``) -- Unicode
          case-insensitive, whitespace-tolerant, no ASCII-only LIKE limitation;
        - number: exact ``origin_msg_id``/``id`` (top rank) AND substring
          ("8837" finds post №58837) -- the old code only did exact equality;
        - returns ``(where, args, search)``; ``search`` is None or a dict with
          the normalized query + numeric form so the ORDER BY ranks the same
          rows the WHERE matched (list and count stay consistent by
          construction)."""
        where: list[str] = []
        args: list = []
        if not include_deleted:
            where.append("p.deleted_at IS NULL")
        if source_id is not None:
            where.append("p.source_id=?"); args.append(source_id)
        if kind:
            where.append("p.kind=?"); args.append(kind)
        if published_only:
            # 3.15.3: «только опубликованные» — a post counts as published
            # when its queue task actually SUCCEEDED (delivered to the
            # destination). Same coordinates as the queue uniqueness key, so
            # the filter can never diverge from the queue's own verdict.
            where.append(
                "EXISTS (SELECT 1 FROM queue q WHERE q.source_id=p.source_id "
                "AND q.tg_msg_id=p.origin_msg_id AND q.status='succeeded')")
        search = None
        if q:
            qn = normalize_query(q)
            if qn:
                num = None
                if qn.lstrip("-").isdigit():
                    num = int(qn.lstrip("-"))
                    where.append(
                        "(p.caption_l LIKE ? OR p.file_names_l LIKE ?"
                        " OR CAST(p.origin_msg_id AS TEXT) LIKE ?)")
                    args += [f"%{qn}%", f"%{qn}%", f"%{num}%"]
                else:
                    where.append(
                        "(p.caption_l LIKE ? OR p.file_names_l LIKE ?)")
                    args += [f"%{qn}%", f"%{qn}%"]
                search = {"qn": qn, "num": num}
        return where, args, search

    @staticmethod
    def _search_order(search: dict | None) -> tuple[str, list]:
        """Deterministic relevance ranking for a non-None search (3.12.0).

        Tier 0 exact id  <  1 exact caption  <  2 caption prefix  <
        3 caption substring  <  4 filename prefix  <  5 filename substring
        <  6 number substring  (partial post number without a text match).
        Ties are broken by (ts DESC, id DESC) -- stable and reproducible.
        A plain text hit can never outrank an exact post number (tier order)."""
        if not search:
            return "p.ts DESC", []
        parts: list[str] = []
        bind: list = []
        num = search.get("num")
        qn = search["qn"]
        if num is not None:
            parts.append("WHEN p.origin_msg_id = ? OR p.id = ? THEN 0")
            bind += [num, num]
        parts.append("WHEN p.caption_l = ? THEN 1"); bind.append(qn)
        parts.append("WHEN p.caption_l LIKE ? || '%' THEN 2"); bind.append(qn)
        parts.append("WHEN p.caption_l LIKE ? THEN 3"); bind.append(f"%{qn}%")
        parts.append("WHEN p.file_names_l LIKE ? || '%' THEN 4"); bind.append(qn)
        parts.append("WHEN p.file_names_l LIKE ? THEN 5"); bind.append(f"%{qn}%")
        if num is not None:
            parts.append("WHEN CAST(p.origin_msg_id AS TEXT) LIKE ? THEN 6")
            bind.append(f"%{num}%")
        parts.append("ELSE 7 END, p.ts DESC, p.id DESC")
        return "CASE " + " ".join(parts), bind

    def list_posts(self, *, source_id: int | None = None, kind: str | None = None,
                   q: str | None = None, limit: int = 100, offset: int = 0,
                   include_deleted: bool = False,
                   published_only: bool = False) -> list[Post]:
        """List posts; ``source_id=None`` -> the GLOBAL catalog (FR-09
        'Previous Posts'). New-first (ts DESC); with a search query the
        deterministic relevance order (see ``_search_order``) is used."""
        where, args, search = self._where_posts(
            source_id=source_id, kind=kind, q=q, include_deleted=include_deleted,
            published_only=published_only)
        order_sql, order_args = self._search_order(search)
        sql = ("SELECT p.* FROM posts p WHERE " + " AND ".join(where) +
               " ORDER BY " + order_sql + " LIMIT ? OFFSET ?")
        args += order_args + [limit, offset]
        rows = self.conn.execute(sql, args).fetchall()
        return self._hydrate_many(rows)

    def count_posts(self, *, source_id: int | None = None, kind: str | None = None,
                    q: str | None = None, published_only: bool = False) -> int:
        where, args, _search = self._where_posts(
            source_id=source_id, kind=kind, q=q, published_only=published_only)
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM posts p WHERE " + " AND ".join(where), args).fetchone()[0])

    # Backward-compatible wrappers (source-scoped, used by existing callers/tests).
    def list_for_source(self, source_id: int, *, kind: str | None = None,
                        q: str | None = None, limit: int = 100,
                        offset: int = 0, include_deleted: bool = False) -> list[Post]:
        return self.list_posts(source_id=source_id, kind=kind, q=q,
                               limit=limit, offset=offset,
                               include_deleted=include_deleted)

    def count_for_source(self, source_id: int, *, kind: str | None = None,
                         q: str | None = None) -> int:
        return self.count_posts(source_id=source_id, kind=kind, q=q)

    # -- mutate ------------------------------------------------------------
    def set_caption(self, post_id: int, *, caption: str, mode: str,
                    template: str | None = None,
                    explicit: bool = True) -> Post:
        # 3.12.0: the normalized search column follows the caption on every
        # edit, so the index can never drift from the displayed text.
        # 3.13.0 T1.1: caption_explicit marks an operator-edited caption
        # (auto-send delivers it as-is); caption_original is never touched.
        self.conn.execute(
            """UPDATE posts SET caption=?, caption_mode=?, caption_template=?,
               caption_explicit=?, caption_l=? WHERE id=?""",
            (caption, mode, template, 1 if explicit else 0,
             norm_search_text(caption), post_id),
        )
        self.conn.commit()
        p = self.get(post_id)
        if p is None:
            raise KeyError(post_id)
        return p

    def set_frame(self, post_id: int, frame_path: str, *, source: str = "manual") -> Post:
        # Atomically replace only on success (callers pass a valid path).
        self.conn.execute(
            "UPDATE posts SET frame_path=?, frame_source=? WHERE id=?",
            (frame_path, source, post_id),
        )
        self.conn.commit()
        p = self.get(post_id)
        if p is None:
            raise KeyError(post_id)
        return p

    def soft_delete(self, post_id: int) -> bool:
        """Remove from the mymp4 view only. The original Telegram message and
        any history/queue events are intentionally preserved."""
        cur = self.conn.execute(
            "UPDATE posts SET deleted_at=? WHERE id=? AND deleted_at IS NULL",
            (time.time(), post_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def restore(self, post_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE posts SET deleted_at=NULL WHERE id=?", (post_id,))
        self.conn.commit()
        return cur.rowcount > 0
