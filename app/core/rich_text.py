"""3.15.4: a SAFE Telegram-markup -> HTML converter (3.15.4 owner batch).

The owner's report: «в описаниях нигде нет форматирования телеграмма (нет
гиперссылок, жирного текста, курсива и так далее)». Source captions arrive
with Telegram's own Markdown syntax (**bold**, [text](url), `code`, …) and
were shown — and sent — as LITERAL text.

This module converts that markup subset to Telegram HTML:

- the text is escaped FIRST (& < >), so any markup we do not understand can
  never inject HTML — the output is always safe for parse_mode="HTML";
- **bold**, *italic* (word-boundary, no nesting inside links),
  __underline__, ~~strikethrough~~, `code`;
- [text](url) -> <a href>; only http(s) URLs are honoured (no javascript:);
- bare http(s) URLs auto-link when not already inside an anchor.

The SAME conversion is used at the send boundary (TelegramSink sends the
caption with parse_mode="HTML") and for the UI preview (rendered_caption.html),
so «превью == отправка» stays true for formatting too.
"""
from __future__ import annotations

import html
import re

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*", re.DOTALL)
_UNDER_RE = re.compile(r"__(?!\s)(.+?)(?<!\s)__", re.DOTALL)
_STRIKE_RE = re.compile(r"~~(?!\s)(.+?)(?<!\s)~~", re.DOTALL)
_ITAL_RE = re.compile(
    r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])")


def to_html(text: str | None) -> str | None:
    """Convert Telegram markdown-ish text to safe Telegram HTML.

    ``None`` passes through as ``None``. Anything unrecognised is escaped
    and stays literal — a failed conversion can only lose formatting, never
    inject markup.
    """
    if text is None:
        return None
    # Keep code spans and links OUT of the emphases pass by masking them
    # with placeholders first (the mask chars are alphanumeric and never
    # collide with markup syntax).
    codes: list[str] = []
    links: list[str] = []

    def _stash_code(m: re.Match) -> str:
        codes.append(m.group(1))
        return f"\x00C{len(codes) - 1}\x00"

    def _stash_link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        links.append((label, url))
        return f"\x00L{len(links) - 1}\x00"

    out = _CODE_RE.sub(_stash_code, text)
    out = _MD_LINK_RE.sub(_stash_link, out)
    # Escape EVERYTHING that remains — incl. any unpaired markup chars.
    out = html.escape(out, quote=False)
    out = _BOLD_RE.sub(r"<b>\1</b>", out)
    out = _UNDER_RE.sub(r"<u>\1</u>", out)
    out = _STRIKE_RE.sub(r"<s>\1</s>", out)
    out = _ITAL_RE.sub(r"<i>\1</i>", out)

    def _unmask(m: re.Match) -> str:
        kind, idx = m.group(1), int(m.group(2))
        if kind == "C":
            return "<code>" + html.escape(codes[idx], quote=False) + "</code>"
        label, url = links[idx]
        safe_label = html.escape(label, quote=False)
        safe_url = html.escape(url, quote=True)
        return f'<a href="{safe_url}">{safe_label}</a>'

    out = re.sub("\x00([CL])(\\d+)\x00", _unmask, out)
    # Auto-link bare URLs that are not already inside an <a href="...">.
    def _autolink(m: re.Match) -> str:
        # The text is already HTML-escaped, so & may appear as &amp; —
        # unescape once, then escape exactly once for the href AND the label.
        url = html.unescape(m.group(0))
        return (f'<a href="{html.escape(url, quote=True)}">'
                f'{html.escape(url, quote=False)}</a>')

    # Skip URLs already embedded in an href attribute.
    parts = re.split(r'(<a href="[^"]+">.*?</a>)', out, flags=re.DOTALL)
    for i in range(0, len(parts), 2):
        parts[i] = _URL_RE.sub(_autolink, parts[i])
    return "".join(parts)