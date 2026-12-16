"""Single source of truth for post caption rendering (3.7.0).

Both the in-app *preview* and the actual *send* path call `render_post_caption`
so they can never diverge. It normalises the caption_mode, applies Telegram's
length limit, and delegates the real substitution to `rules.apply_caption`
(which already knows the template variables). This is what makes the preview a
faithful representation of the delivered post.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core import rules
from app.core.posts import Post

# Telegram's hard limit for a plain text message.
TG_TEXT_LIMIT = 4096
# Telegram Bot API hard limit for a MEDIA caption (send_file caption, album
# caption). A caption longer than this makes the whole send fail with a
# Bad Request — the product therefore enforces 1024 for media posts and
# 4096 only for text-only posts (product-completion FR-05: the previous
# 4096-for-everything limit let the editor «save» a caption that the send
# path could never deliver).
TG_MEDIA_CAPTION_LIMIT = 1024


def caption_limit(post: Post | None) -> int:
    """The deliverable caption limit for a post: 1024 for media, 4096 for text.

    Unknown/missing kind is treated as MEDIA (conservative): an over-limit
    caption on a media post fails the ENTIRE send, so clamping to 1024 is
    always deliverable, while 4096 would silently break delivery."""
    kind = getattr(post, "kind", None) or ""
    if kind in ("text", "link"):
        return TG_TEXT_LIMIT
    return TG_MEDIA_CAPTION_LIMIT


@dataclass
class RenderedCaption:
    text: str
    truncated: bool
    original_length: int
    limit: int

    def to_dict(self) -> dict:
        return {"text": self.text, "truncated": self.truncated,
                "original_length": self.original_length, "limit": self.limit}


def render_post_caption(post: Post, *, vars_: dict | None = None) -> RenderedCaption:
    """Render the final caption for `post` using its own caption config.

    `vars_` supplies the template variables (source/date/time/category/...);
    callers that don't have them can pass {} and the renderer still enforces the
    mode + length limit. The result is what both the preview and the send path
    use, so they always agree.
    """
    mode = (post.caption_mode or rules.CAP_KEEP)
    original = post.caption or ""
    # Post-level editing semantics: when the user typed a custom description and
    # there is no template, 'replace' means "the caption text IS the final text".
    # When a template is present, we let rules.apply_caption do the substitution.
    has_template = bool((post.caption_template or "").strip())
    if mode == rules.CAP_REPLACE and not has_template:
        out = (original or "").strip("\n")
    else:
        cfg = rules.RuleConfig(caption_mode=mode, caption_template=post.caption_template)
        out = rules.apply_caption(cfg, original, vars_ or {})
        out = (out or "").strip("\n")
    truncated = False
    limit = caption_limit(post)
    if len(out) > limit:
        # Keep the tail (where a template usually appends the source/date) by
        # trimming the head; this is an honest, deterministic truncation.
        out = out[-limit:]
        truncated = True
    return RenderedCaption(text=out, truncated=truncated,
                           original_length=len(original), limit=limit)


def _utf16_spans(text):
    """UTF-16 code-unit layout of `text` (Telegram's entity unit).

    Returns (starts, total) where `starts` is the set of UTF-16 positions at
    which a code point BEGINS and `total` is the UTF-16 length. Positions
    strictly inside a surrogate pair are neither a start nor `total`, so a
    boundary check against this set rejects entities that begin or end
    mid-pair. Characters outside the BMP (emoji, most symbols) occupy 2
    units; all others occupy 1. Python `len()` counts code points and is
    the WRONG unit for Telegram MessageEntity offsets.
    """
    pos = 0
    starts = set()
    for ch in text:
        starts.add(pos)
        pos += 2 if ord(ch) > 0xFFFF else 1
    starts.add(pos)
    return starts, pos


def entities_for_send(original_text, entities, final_text):
    """Pass the SOURCE message's Telegram entities through to a custom send
    — but ONLY when the final caption is byte-identical to the source text,
    so every entity offset still points at the same characters.

    Any edit, template substitution or truncation invalidates the offsets;
    in that case the caption goes as plain literal text (parse_mode=None at
    the call site so Telegram never re-parses `*_~` markup out of user text).

    3.14.2 CORRECTNESS: Telegram MessageEntity offsets/lengths are counted in
    UTF-16 code units (Telethon follows the TL layer), NOT Python code
    points. Validation therefore works in UTF-16 units and additionally
    rejects an entity whose start/end falls strictly inside a surrogate pair
    (an emoji is 2 units). 3.14.1 validated against `len(original_text)`
    (code points), which both REJECTED legitimate entities whenever the
    caption contained any non-BMP character (e.g. an emoji shifted every
    later offset by +1 per emoji) and ACCEPTED bogus code-point offsets.

    The entity objects themselves are passed through untouched — offsets are
    already in the unit Telegram expects.

    Returns the entity list (as received from Telethon) or None.
    """
    if not entities or original_text is None:
        return None
    if final_text != original_text:
        return None
    starts, total = _utf16_spans(original_text)
    out = []
    for ent in entities:
        o = getattr(ent, "offset", None)
        ln = getattr(ent, "length", None)
        if not isinstance(o, int) or not isinstance(ln, int) or isinstance(o, bool) \
                or isinstance(ln, bool):
            return None
        if o < 0 or ln <= 0 or o + ln > total:
            return None
        # both boundaries must land on a code-point edge (or EOF) — never
        # strictly inside a surrogate pair
        if o not in starts or (o + ln) not in starts:
            return None
        out.append(ent)
    return out
