"""Content-type classification, media filters, keyword rules and caption
templates for tg-video.

Rule inheritance is: source-level > category-level > global. The effective
configuration is computed per message by ``RuleResolver``.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

# Content types (matching the Telegram media attributes, not file extension).
TYPE_VIDEO = "video"
TYPE_VIDEO_NOTE = "video_note"
TYPE_ANIMATION = "animation"
TYPE_PHOTO = "photo"
TYPE_DOCUMENT = "document"
TYPE_ALBUM = "album"
TYPE_OTHER = "other"
# FR-07 (product-completion): a text message carrying a link is NOT plain
# text — operators route link posts separately (topics «только ссылки»).
# No media + a URL entity (or an URL-looking text) => TYPE_LINK.
TYPE_LINK = "link"

# Every content type the policy can allow/deny (used by Topics preview matrix).
ALL_TYPES = (TYPE_VIDEO, TYPE_VIDEO_NOTE, TYPE_ANIMATION, TYPE_PHOTO,
             TYPE_DOCUMENT, TYPE_ALBUM, TYPE_OTHER, TYPE_LINK)

# Caption modes
CAP_KEEP = "keep"
CAP_PREPEND = "prepend"
CAP_APPEND = "append"
CAP_REPLACE = "replace"
CAP_REMOVE = "remove"

KEYWORD_ANY = "any"
KEYWORD_ALL = "all"
KEYWORD_PHRASE = "phrase"
KEYWORD_REGEX = "regex"

_TYPE_COLS = ("allow_video", "allow_video_note", "allow_animation",
              "allow_photo", "allow_document")
_NUM_COLS = ("min_duration", "max_duration", "min_size", "max_size",
             "min_resolution", "max_resolution")


@dataclass
class RuleConfig:
    allow_video: bool = True
    allow_video_note: bool = False
    allow_animation: bool = False
    allow_photo: bool = False
    allow_document: bool = False
    allow_album: bool = True
    # Plain text / link posts (no media). Conservative default: OFF, matching
    # the photo/document defaults — text is only routed when explicitly allowed.
    allow_text: bool = False
    # FR-07: links get their OWN switch. None = «не задано» -> follows
    # allow_text (existing configs keep behaving exactly as before this
    # field existed). 0/1 = explicit operator decision.
    allow_link: bool | None = None
    # FR-07: document filters — comma-separated file extensions ("mp4,mkv")
    # and MIME types ("video/mp4,image/*"). NULL/empty = filter inactive.
    file_exts: str | None = None
    file_mimes: str | None = None
    min_duration: int | None = None
    max_duration: int | None = None
    min_size: int | None = None
    max_size: int | None = None
    min_resolution: int | None = None
    max_resolution: int | None = None
    include_keywords: str | None = None
    exclude_keywords: str | None = None
    keyword_mode: str = KEYWORD_ANY
    caption_mode: str = CAP_KEEP
    caption_template: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def classify_media(message) -> str:
    """Return the content type of a Telethon message based on real media attrs."""
    if getattr(message, "video_note", None):
        return TYPE_VIDEO_NOTE
    if getattr(message, "gif", None):
        return TYPE_ANIMATION
    if getattr(message, "photo", None):
        return TYPE_PHOTO
    if getattr(message, "video", None):
        return TYPE_VIDEO
    doc = getattr(message, "document", None)
    if doc is not None:
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("video/"):
            return TYPE_VIDEO
        if mime.startswith("image/gif"):
            return TYPE_ANIMATION
        return TYPE_DOCUMENT
    # FR-07: no media at all — a LINK message is a distinct type, not «other».
    # Detected via real Telegram URL entities when available, plus a
    # conservative text fallback (fake clients / plain forwards).
    if _message_has_link(message):
        return TYPE_LINK
    return TYPE_OTHER

_URL_RE = re.compile(r"(?:https?://|www\.|t\.me/)", re.IGNORECASE)


def _message_has_link(message) -> bool:
    """True when the message carries a clickable link (entity or text URL)."""
    entities = getattr(message, "entities", None) or []
    for e in entities:
        name = type(e).__name__
        if name in ("MessageEntityTextLink", "MessageEntityTypeUrl"):
            return True
        if getattr(e, "url", None):
            return True
    text = getattr(message, "text", "") or ""
    return bool(_URL_RE.search(text))


def media_meta(message) -> dict:
    """Extract numeric media metadata that Telegram actually provided."""
    meta = {"duration": None, "size": None, "width": None, "height": None,
            "file_name": None, "mime": None}
    file = getattr(message, "file", None) or getattr(message, "document", None)
    if file is None:
        video = getattr(message, "video", None)
        if video is not None:
            file = video
    if file is not None:
        meta["duration"] = int(getattr(file, "duration", 0) or 0)
        meta["size"] = int(getattr(file, "size", 0) or 0)
        w = getattr(file, "w", None) or getattr(file, "width", None)
        h = getattr(file, "h", None) or getattr(file, "height", None)
        meta["width"] = int(w) if w else None
        meta["height"] = int(h) if h else None
        # FR-07: document filters need the REAL file name + MIME (not just
        # the name): mime_type comes from Telegram's own attribution.
        fname = getattr(file, "file_name", None)
        if fname:
            meta["file_name"] = str(fname)
        mime = getattr(file, "mime_type", None)
        if mime:
            meta["mime"] = str(mime).lower()
    photo = getattr(message, "photo", None)
    if photo is not None and meta["width"] is None:
        sizes = getattr(photo, "sizes", None)
        if sizes:
            last = sizes[-1]
            meta["width"] = getattr(last, "w", None)
            meta["height"] = getattr(last, "h", None)
    return meta


def _match_file_filters(meta: dict, cfg) -> tuple[bool, str | None]:
    """FR-07: extension + MIME filters for documents. Inactive when either
    list is empty. An active filter on a message WITHOUT file metadata cannot
    be verified — such messages are REJECTED with an honest reason (accepting
    unverifiable files would make the filter decorative)."""
    exts = [e.strip().lower().lstrip(".") for e in (cfg.file_exts or "").split(",") if e.strip()]
    mimes = [m.strip().lower() for m in (cfg.file_mimes or "").split(",") if m.strip()]
    if not exts and not mimes:
        return True, None
    fname = meta.get("file_name") or ""
    mime = (meta.get("mime") or "").lower()
    if exts:
        ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
        if ext not in exts:
            return False, (f"расширение файла «{ext or '?'}» не в списке "
                           f"разрешённых ({cfg.file_exts})")
    if mimes:
        ok = any((m.endswith("/*") and mime.startswith(m[:-1])) or m == mime
                 for m in mimes)
        if not ok:
            return False, (f"MIME-тип «{mime or '?'}» не в списке разрешённых "
                           f"({cfg.file_mimes})")
    return True, None


def file_refusal_is_unverifiable(cfg, meta, reason) -> bool:
    """TRI-STATE PRIORITY helper (final blocker closure pass).

    ``_match_file_filters`` refuses an active file filter when the message
    carries no file metadata at all. Whether that refusal is a PROVEN
    violation or an honest UNKNOWN depends on the metadata:

    - meta present but the field genuinely missing (Telegram never sent a
      MIME/name for a file that exists): the send path REFUSES with the
      identical verified verdict — this counts as proven incompatibility;
    - meta ENTIRELY absent (pre-v16 post, unrecoverable anchor): the file
      may well be of an allowed type — the refusal is "cannot verify",
      i.e. UNKNOWN, never a demonstrated breach.
    """
    if not reason:
        return False
    if meta:
        return False  # known metadata: evaluate()'s refusal is verified
    return (reason.startswith("расширение файла")
            or reason.startswith("MIME-тип"))


def resolution(meta: dict) -> int | None:
    """Largest dimension as a simple resolution proxy, or None."""
    w = meta.get("width"); h = meta.get("height")
    if w is None or h is None:
        return None
    return max(int(w), int(h))


def meta_sufficiency(cfg, meta) -> list[str]:
    """FR-06 (data-integrity pass): the numeric filters that CANNOT be
    verified against this metadata (Telegram never provided the field).
    Callers must report an honest "unknown" instead of a passing verdict:
    ``evaluate()`` skips None-valued filters, so a silent pass there is not
    evidence of compatibility."""
    missing: list[str] = []
    m = meta or {}
    if ((cfg.min_duration is not None or cfg.max_duration is not None)
            and m.get("duration") is None):
        missing.append("duration")
    if ((cfg.min_resolution is not None or cfg.max_resolution is not None)
            and resolution(m) is None):
        missing.append("resolution")
    return missing


def preview_sufficiency(cfg, meta) -> list[str]:
    """The route-PREVIEW unknown model: every active filter whose required
    data is not verifiable from this metadata.

    Unlike ``meta_sufficiency`` (numeric filters on known metadata) this also
    covers the file filters — but ONLY for metadata that is absent entirely
    (a post captured before schema v16, or an unrecoverable anchor): then
    every active filter is unknown, and the preview must never turn that
    into a silent pass (evaluate() would skip the None fields) nor into a
    dishonest refusal.

    When metadata IS present but genuinely lacks a field (Telegram never
    sent a MIME/file name), the SEND path refuses via
    ``_match_file_filters`` — the preview keeps the identical verified
    refusal through ``evaluate()`` (one rule, both sides).
    """
    missing = meta_sufficiency(cfg, meta)
    if meta:  # known metadata: file fields are verified by evaluate() itself
        return missing
    exts = [e for e in (getattr(cfg, "file_exts", None) or "").split(",") if e.strip()]
    mimes = [m for m in (getattr(cfg, "file_mimes", None) or "").split(",") if m.strip()]
    if exts:
        missing.append("file_name")
    if mimes:
        missing.append("mime")
    return missing


def active_filter_gaps(cfg, media_type, meta) -> list[str]:
    """The SEND-path unknown model: active numeric filters that CANNOT be
    verified for THIS media type from the live metadata.

    A video-type delivery with an active duration/resolution filter that the
    metadata cannot answer must never pass silently as "compatible" — the
    caller refuses the automatic send instead. Type-scoped on purpose:
    photos/documents are not judged by filters that cannot apply to them
    (no false refusals for inactive/unapplicable rules)."""
    gaps: list[str] = []
    m = meta or {}
    if media_type in ("video", "video_note", "animation"):
        gaps = meta_sufficiency(cfg, m)
    return gaps


def album_item_violations(cfg, items_meta):
    """FR-06 album semantics — ONE rule used by BOTH routing modes and by the
    preview AND the send path: an album qualifies only if EVERY item passes
    the category's file filters (extension/MIME). Returns
    ``(pos, origin_msg_id, reason)`` for the first failing item, or
    ``(None, None, None)`` when all items pass. An item WITHOUT file
    metadata while a file filter is active is refused by
    ``_match_file_filters`` — unverifiable files are never presumed OK."""
    for idx, m in enumerate(items_meta or []):
        ok, why = _match_file_filters(m or {}, cfg)
        if not ok:
            msg_id = m.get("msg_id") if isinstance(m, dict) else None
            return idx + 1, msg_id, why
    return None, None, None


def _split_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.replace(",", "\n").split("\n") if p.strip()]


def keywords_match(text: str, keywords: list[str], mode: str) -> bool:
    """Return True if the keyword rule is satisfied (or no keywords set)."""
    if not keywords:
        return True
    if mode == KEYWORD_REGEX:
        try:
            return any(re.search(k, text, re.IGNORECASE) for k in keywords)
        except re.error:
            return False
    if mode == KEYWORD_ALL:
        return all(k.lower() in text.lower() for k in keywords)
    if mode == KEYWORD_PHRASE:
        return any(k.lower() in text.lower() for k in keywords)
    # default: any word
    return any(k.lower() in text.lower() for k in keywords)


def _row_partial(row) -> dict:
    """Return only the explicitly-set rule columns of a settings row."""
    if row is None:
        return {}
    out = {}
    for c in _TYPE_COLS:
        v = row[c]
        if v is not None:
            out[c] = bool(v)
    out["allow_album"] = bool(row["allow_album"]) if row["allow_album"] is not None else True
    # allow_text is nullable: unset (None) == default False (conservative).
    # Guarded access: the column only exists from v11 onward.
    try:
        allow_text = row["allow_text"]
    except (IndexError, KeyError):
        allow_text = None
    if allow_text is not None:
        out["allow_text"] = bool(allow_text)
    # FR-07 columns (v15): guarded — old DBs may not have them yet.
    try:
        allow_link = row["allow_link"]
    except (IndexError, KeyError):
        allow_link = None
    if allow_link is not None:
        out["allow_link"] = bool(allow_link)
    for c in ("file_exts", "file_mimes"):
        try:
            v = row[c]
        except (IndexError, KeyError):
            v = None
        if v:
            out[c] = v
    for c in _NUM_COLS:
        v = row[c]
        if v is not None:
            out[c] = int(v)
    if row["include_keywords"] is not None:
        out["include_keywords"] = row["include_keywords"]
    if row["exclude_keywords"] is not None:
        out["exclude_keywords"] = row["exclude_keywords"]
    if row["keyword_mode"]:
        out["keyword_mode"] = row["keyword_mode"]
    if row["caption_mode"]:
        out["caption_mode"] = row["caption_mode"]
    if row["caption_template"] is not None:
        out["caption_template"] = row["caption_template"]
    return out


class RuleResolver:
    """Computes effective per-message rules with source > category > global."""

    _GLOBAL_PREFIX = "rule."

    def __init__(self, conn) -> None:
        self.conn = conn

    _STR_COLS = ("include_keywords", "exclude_keywords", "keyword_mode",
                 "caption_mode", "caption_template", "file_exts", "file_mimes")
    _NULLABLE_STR_COLS = ("include_keywords", "exclude_keywords", "caption_template",
                          "file_exts", "file_mimes")

    def global_config(self) -> RuleConfig:
        base = RuleConfig()
        for k in _TYPE_COLS + _NUM_COLS + ("allow_album", "allow_text", "allow_link"):
            v = self.conn.execute(
                "SELECT value FROM settings WHERE key=?", (self._GLOBAL_PREFIX + k,)).fetchone()
            if v and v["value"] not in ("", "None"):
                try:
                    val = v["value"]
                    if k in _TYPE_COLS or k in ("allow_album", "allow_text"):
                        setattr(base, k, val == "1")
                    elif k == "allow_link":
                        # tri-state: "null" = unset (follows allow_text)
                        setattr(base, k, None if val == "null" else val == "1")
                    else:
                        setattr(base, k, int(val) if val != "null" else None)
                except ValueError:
                    pass
        for k in self._STR_COLS:
            v = self.conn.execute(
                "SELECT value FROM settings WHERE key=?", (self._GLOBAL_PREFIX + k,)).fetchone()
            if v is None:
                continue
            val = v["value"]
            if val in ("", "None", "null"):
                if k in self._NULLABLE_STR_COLS:
                    setattr(base, k, None)
                # modes keep their dataclass defaults when stored empty
            else:
                setattr(base, k, val)
        return base

    def category_partial(self, category_id: int) -> dict:
        row = self.conn.execute(
            "SELECT * FROM category_settings WHERE category_id=?", (category_id,)).fetchone()
        return _row_partial(row)

    def source_partial(self, source_id: int) -> dict:
        row = self.conn.execute(
            "SELECT * FROM source_settings WHERE source_id=?", (source_id,)).fetchone()
        return _row_partial(row)

    def effective(self, source_id: int, category_id: int | None) -> RuleConfig:
        cfg = self.global_config()
        if category_id is not None:
            for k, v in self.category_partial(category_id).items():
                setattr(cfg, k, v)
            # Preserve legacy per-category minimum duration unless rules
            # override it explicitly.
            if cfg.min_duration is None:
                row = self.conn.execute(
                    "SELECT min_seconds FROM categories WHERE id=?", (category_id,)).fetchone()
                if row and row["min_seconds"]:
                    cfg.min_duration = int(row["min_seconds"])
        for k, v in self.source_partial(source_id).items():
            setattr(cfg, k, v)
        return cfg

    def evaluate_message(self, message, *, source_id: int,
                         category_id: int | None,
                         media_type: str | None = None) -> tuple[bool, str | None]:
        cfg = self.effective(source_id, category_id)
        mtype = media_type or classify_media(message)
        meta = media_meta(message)
        text = getattr(message, "text", "") or ""
        return evaluate(cfg, mtype, meta, text)

    # -- persistence ------------------------------------------------------
    def save_source_rules(self, source_id: int, data: dict) -> None:
        self._save("source_settings", "source_id", source_id, data)

    def save_category_rules(self, category_id: int, data: dict) -> None:
        self._save("category_settings", "category_id", category_id, data)

    def _save(self, table: str, pk: str, pk_val: int, data: dict) -> None:
        cols = _TYPE_COLS + _NUM_COLS + ("allow_album", "allow_text",
                                         "allow_link", "file_exts", "file_mimes",
                                         "include_keywords",
                                         "exclude_keywords", "keyword_mode",
                                         "caption_mode", "caption_template",
                                         "inherit_rules")
        # An explicit null means "clear this limit" for the nullable columns
        # (numbers, allow_text, allow_link, file filters, strings) -> SQL NULL.
        # The boolean columns are NOT NULL in the schema and have no unset
        # state: an explicit null there is skipped (column unchanged), never
        # silently stored as false.
        _NOTNULL_BOOL = _TYPE_COLS + ("allow_album",)
        present = [c for c in cols if c in data
                   and not (data[c] is None and c in _NOTNULL_BOOL)]
        if not present:
            return
        values = []
        for c in present:
            v = data[c]
            if c in _TYPE_COLS or c in ("allow_album", "allow_text", "allow_link"):
                # tri-state: the "auto" marker persists the UNSET state
                # (SQL NULL -> follow allow_text); True/False persist 1/0;
                # an explicit null on the nullable columns clears to NULL.
                if v is None:
                    pass  # nullable bool column: explicit clear -> NULL
                elif c == "allow_link" and v == "auto":
                    v = None
                else:
                    v = 1 if v else 0
            values.append(v)
        col_sql = ",".join(present)
        place = ",".join("?" * len(present))
        up = ",".join(f"{c}=excluded.{c}" for c in present)
        self.conn.execute(
            f"INSERT INTO {table}({pk},{col_sql}) VALUES(?,{place}) "
            f"ON CONFLICT({pk}) DO UPDATE SET {up}",
            [pk_val] + values)
        self.conn.commit()


def evaluate(cfg: RuleConfig, media_type: str, meta: dict,
             text: str) -> tuple[bool, str | None]:
    """Return (allowed, reason). When allowed, reason is None."""
    allow_map = {
        TYPE_VIDEO: cfg.allow_video, TYPE_VIDEO_NOTE: cfg.allow_video_note,
        TYPE_ANIMATION: cfg.allow_animation, TYPE_PHOTO: cfg.allow_photo,
        TYPE_DOCUMENT: cfg.allow_document, TYPE_ALBUM: cfg.allow_album,
    }
    if media_type == TYPE_LINK:
        # FR-07: an explicit allow_link wins; unset (None) follows allow_text
        # so every pre-existing configuration keeps its exact behaviour.
        allow = cfg.allow_link if cfg.allow_link is not None else cfg.allow_text
        if not allow:
            return False, "тип «link» (сообщение со ссылкой) не разрешён"
    elif media_type == TYPE_OTHER:
        allow = cfg.allow_text
        if not allow:
            return False, f"тип «{media_type}» не разрешён"
    else:
        allow = allow_map.get(media_type, False)
        if not allow:
            return False, f"тип «{media_type}» не разрешён"

    duration = meta.get("duration")
    if duration is not None:
        if cfg.min_duration is not None and duration < cfg.min_duration:
            return False, f"длительность {duration}с меньше минимума {cfg.min_duration}с"
        if cfg.max_duration is not None and duration > cfg.max_duration:
            return False, f"длительность {duration}с больше максимума {cfg.max_duration}с"
    size = meta.get("size")
    if size is not None:
        if cfg.min_size is not None and size < cfg.min_size:
            return False, f"размер меньше минимума {cfg.min_size}"
        if cfg.max_size is not None and size > cfg.max_size:
            return False, f"размер больше максимума {cfg.max_size}"
    res = resolution(meta)
    if res is not None:
        if cfg.min_resolution is not None and res < cfg.min_resolution:
            return False, f"разрешение ниже минимума {cfg.min_resolution}"
        if cfg.max_resolution is not None and res > cfg.max_resolution:
            return False, f"разрешение выше максимума {cfg.max_resolution}"
    # FR-07: extension / MIME filters (documents).
    ok_f, why_f = _match_file_filters(meta, cfg)
    if not ok_f:
        return False, why_f
    inc = _split_keywords(cfg.include_keywords)
    if inc and not keywords_match(text, inc, cfg.keyword_mode):
        return False, "ключевые слова (include) не совпадают"
    exc = _split_keywords(cfg.exclude_keywords)
    # FR-07: exclude honoured the configured keyword_mode (was hardcoded
    # KEYWORD_ANY — «исключать по точной фразе» silently degraded to «any»).
    if exc and keywords_match(text, exc, cfg.keyword_mode):
        return False, "найдено запрещённое слово (exclude)"
    return True, None

# ---------------------------------------------------------------------------
# Caption templates
# ---------------------------------------------------------------------------

def render_template(template: str, vars_: dict) -> str:
    """Substitute {var} placeholders. Unknown vars become empty strings."""
    def _sub(m):
        key = m.group(1)
        val = vars_.get(key)
        return val if val is not None else ""
    return re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", _sub, template or "")


def apply_caption(cfg: RuleConfig, original: str, vars_: dict) -> str:
    """Produce the final caption according to cfg.caption_mode."""
    orig = original or ""
    if cfg.caption_mode == CAP_KEEP:
        return orig
    if cfg.caption_mode == CAP_REMOVE:
        return ""
    tpl = render_template(cfg.caption_template or "", vars_)
    if cfg.caption_mode == CAP_REPLACE:
        return tpl
    if cfg.caption_mode == CAP_PREPEND:
        return (tpl + "\n" + orig) if orig else tpl
    if cfg.caption_mode == CAP_APPEND:
        return (orig + "\n" + tpl) if orig else tpl
    return orig


def caption_vars(*, source_title, source_username, date, time, original_caption,
                 category, source_link) -> dict:
    return {
        "source_title": source_title or "",
        "source_username": source_username or "",
        "date": date or "",
        "time": time or "",
        "original_caption": original_caption or "",
        "category": category or "",
        "source_link": source_link or "",
    }


def preview_caption(cfg: RuleConfig, original: str, vars_: dict) -> str:
    """Render a sample caption for UI previews (safe, HTML-escaped not applied)."""
    return apply_caption(cfg, original, vars_)
