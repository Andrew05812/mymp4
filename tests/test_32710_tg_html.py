"""3.27.10 — to_telegram_html: the send boundary must not carry the Mini
App ``data-ext`` marker. Telegram's HTML parser does not know that
attribute and anchors degrade to PLAIN text (owner: «гиперссылки
отображаются обычными ссылками»)."""
from __future__ import annotations

from app.core.rich_text import to_html, to_telegram_html

MD = ("[\U0001f525Share](https://t.me/share/x?a=1&b=2)\n\n"
      "bare t.me/addlist/AAA\n\n[**Bold** label](https://t.me/y)")


def test_to_telegram_html_strips_data_ext_everywhere():
    ui = to_html(MD)
    tg = to_telegram_html(MD)
    assert ui is not None and tg is not None
    assert 'data-ext="1"' in ui          # the Mini App preview NEEDS it
    assert "data-ext" not in tg          # Telegram must never see it
    # the anchors and their hrefs survive the strip intact
    assert '<a href="https://t.me/share/x?a=1&amp;b=2">' in tg
    assert '<a href="https://t.me/y"><b>Bold</b> label</a>' in tg
    assert '<a href="https://t.me/addlist/AAA">t.me/addlist/AAA</a>' in tg


def test_to_telegram_html_none_passthrough():
    assert to_telegram_html(None) is None
    assert to_telegram_html("") == ""