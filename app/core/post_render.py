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

# Telegram's hard limit for a single caption/message text.
TG_TEXT_LIMIT = 4096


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
    if len(out) > TG_TEXT_LIMIT:
        # Keep the tail (where a template usually appends the source/date) by
        # trimming the head; this is an honest, deterministic truncation.
        out = out[-TG_TEXT_LIMIT:]
        truncated = True
    return RenderedCaption(text=out, truncated=truncated,
                           original_length=len(original), limit=TG_TEXT_LIMIT)


def entities_for_send(original_text, entities, final_text):
    """3.14.1: pass the SOURCE message's Telegram entities through to a
    custom send — but ONLY when the final caption is byte-identical to the
    source text, so every entity offset still points at the same characters.

    Any edit, template substitution or truncation invalidates the offsets;
    in that case the caption goes as plain literal text (parse_mode=None at
    the call site so Telegram never re-parses `*_~` markup out of user text).
    This is the documented resolution of the long-standing "entities lost on
    custom send" limitation: unedited captions now keep bold/italic/code/
    links in the destination channel; edited captions stay WYSIWYG-literal
    instead of being silently re-parsed as Markdown.

    Returns the entity list (as received from Telethon) or None.
    """
    if not entities or original_text is None:
        return None
    if final_text != original_text:
        return None
    out = []
    for ent in entities:
        o = getattr(ent, "offset", None)
        ln = getattr(ent, "length", None)
        if not isinstance(o, int) or not isinstance(ln, int):
            return None
        if o < 0 or ln <= 0 or o + ln > len(original_text):
            return None
        out.append(ent)
    return out
