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
