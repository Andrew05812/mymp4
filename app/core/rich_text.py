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
# 3.15.5: bare Telegram links WITHOUT a scheme («t.me/+abc», «@channel»-free
# form) — the owner's captions carry them constantly and they stayed plain
# text (no hypertransition). t.me/telegram.me only; @-mentions are NOT
# autolinked (their URL shape depends on the account context — honest links).
_BARE_TG_RE = re.compile(
    r"(?<![\w/@.])(?:t\.me|telegram\.me)/[^\s<>\"')\]]+", re.IGNORECASE)


def _emph(escaped: str) -> str:
    """Emphasis passes over ALREADY-ESCAPED text (3.15.5: also applied to
    link labels so «[**Щавель**](url)» renders a BOLD label, not literal
    asterisks inside the anchor)."""
    out = _BOLD_RE.sub(r"<b>\1</b>", escaped)
    out = _UNDER_RE.sub(r"<u>\1</u>", out)
    out = _STRIKE_RE.sub(r"<s>\1</s>", out)
    out = _ITAL_RE.sub(r"<i>\1</i>", out)
    return out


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
    out = _emph(out)

    def _unmask(m: re.Match) -> str:
        kind, idx = m.group(1), int(m.group(2))
        if kind == "C":
            return "<code>" + html.escape(codes[idx], quote=False) + "</code>"
        label, url = links[idx]
        # the label was stashed RAW — escape then apply the same emphasis
        # passes so nested **bold**/*italic* inside a link work
        safe_label = _emph(html.escape(label, quote=False))
        safe_url = html.escape(url, quote=True)
        # data-ext: the Mini App WebView ignores target=_blank; the delegated
        # click handler in ui-logic.js opens data-ext anchors through
        # Telegram.WebApp.openLink (3.15.4 mechanism, 3.15.5: caption links
        # were the LAST anchors missing the attribute — owner defect #2).
        return f'<a data-ext="1" href="{safe_url}">{safe_label}</a>'

    out = re.sub("\x00([CL])(\\d+)\x00", _unmask, out)
    # Auto-link bare URLs that are not already inside an <a href="...">.
    def _autolink(m: re.Match) -> str:
        # The text is already HTML-escaped, so & may appear as &amp; —
        # unescape once, then escape exactly once for the href AND the label.
        url = html.unescape(m.group(0))
        return (f'<a data-ext="1" href="{html.escape(url, quote=True)}">'
                f'{html.escape(url, quote=False)}</a>')

    # Skip URLs already embedded in an href attribute. NOTE (3.15.5): the
    # pattern must tolerate attributes BETWEEN <a and href (our anchors carry
    # data-ext="1") — a strict '<a href="' prefix let the autolinker rewrite
    # the URL INSIDE the href and corrupt every link.
    parts = re.split(r'(<a\b[^>]*>.*?</a>)', out, flags=re.DOTALL)

    def _autolink_tg(m: re.Match) -> str:
        tok = html.unescape(m.group(0))
        url = "https://" + tok
        return (f'<a data-ext="1" href="{html.escape(url, quote=True)}">'
                f'{html.escape(tok, quote=False)}</a>')

    for i in range(0, len(parts), 2):
        parts[i] = _URL_RE.sub(_autolink, parts[i])
        # bare t.me/telegram.me links (never inside an existing anchor —
        # the split guarantees this segment has no <a>…</a> pairs)
        parts[i] = _BARE_TG_RE.sub(_autolink_tg, parts[i])
    return "".join(parts)

def to_telegram_html(text: str | None) -> str | None:
    """3.27.10: :func:`to_html` output made safe for TELEGRAM's HTML parser.

    ``data-ext`` is a Mini App WebView marker (the click handler in
    ui-logic.js); Telegram's parse_mode=HTML does not know that attribute
    and anchors carrying it degrade to PLAIN text -- owner defect:
    "links shown as ordinary text, formatting not applied" (02.01). The
    same converter serves the UI preview (needs data-ext) and the send
    boundary (must not carry it), so strip it here only.
    """
    out = to_html(text)
    if out is None:
        return None
    return out.replace(' data-ext="1"', '')
