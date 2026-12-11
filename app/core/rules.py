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

# Every content type the policy can allow/deny (used by Topics preview matrix).
ALL_TYPES = (TYPE_VIDEO, TYPE_VIDEO_NOTE, TYPE_ANIMATION, TYPE_PHOTO,
             TYPE_DOCUMENT, TYPE_ALBUM, TYPE_OTHER)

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
    return TYPE_OTHER


def media_meta(message) -> dict:
    """Extract numeric media metadata that Telegram actually provided."""
    meta = {"duration": None, "size": None, "width": None, "height": None}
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
    photo = getattr(message, "photo", None)
    if photo is not None and meta["width"] is None:
        sizes = getattr(photo, "sizes", None)
        if sizes:
            last = sizes[-1]
            meta["width"] = getattr(last, "w", None)
            meta["height"] = getattr(last, "h", None)
    return meta


def resolution(meta: dict) -> int | None:
    """Largest dimension as a simple resolution proxy, or None."""
    w = meta.get("width"); h = meta.get("height")
    if w is None or h is None:
        return None
    return max(int(w), int(h))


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
                 "caption_mode", "caption_template")
    _NULLABLE_STR_COLS = ("include_keywords", "exclude_keywords", "caption_template")

    def global_config(self) -> RuleConfig:
        base = RuleConfig()
        for k in _TYPE_COLS + _NUM_COLS + ("allow_album", "allow_text"):
            v = self.conn.execute(
                "SELECT value FROM settings WHERE key=?", (self._GLOBAL_PREFIX + k,)).fetchone()
            if v and v["value"] not in ("", "None"):
                try:
                    val = v["value"]
                    if k in _TYPE_COLS or k in ("allow_album", "allow_text"):
                        setattr(base, k, val == "1")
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
        cols = _TYPE_COLS + _NUM_COLS + ("allow_album", "allow_text", "include_keywords",
                                         "exclude_keywords", "keyword_mode",
                                         "caption_mode", "caption_template",
                                         "inherit_rules")
        present = [c for c in cols if c in data]
        if not present:
            return
        values = []
        for c in present:
            v = data[c]
            if c in _TYPE_COLS or c in ("allow_album", "allow_text"):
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
    allow = {
        TYPE_VIDEO: cfg.allow_video, TYPE_VIDEO_NOTE: cfg.allow_video_note,
        TYPE_ANIMATION: cfg.allow_animation, TYPE_PHOTO: cfg.allow_photo,
        TYPE_DOCUMENT: cfg.allow_document, TYPE_ALBUM: cfg.allow_album,
        TYPE_OTHER: cfg.allow_text,
    }.get(media_type, False)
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
    inc = _split_keywords(cfg.include_keywords)
    if inc and not keywords_match(text, inc, cfg.keyword_mode):
        return False, "ключевые слова (include) не совпадают"
    exc = _split_keywords(cfg.exclude_keywords)
    if exc and keywords_match(text, exc, KEYWORD_ANY):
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
