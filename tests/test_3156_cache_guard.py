# 3.15.6 (owner: «многое долго грузится»): /static/* is now cached for 7
# days (immutable), which is ONLY safe because every asset URL in index.html
# carries a ?v= release tag — the query string is part of the cache key, so a
# deploy bumps ?v and stale URLs are simply never requested again. This guard
# turns that discipline into a test: an asset reference without ?v= (or a
# duplicated/missing tag) fails CI before a stale-build incident can ship.
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _index_html() -> str:
    return (ROOT / "index.html").read_text(encoding="utf-8")


def test_every_static_asset_has_a_version_tag():
    html = _index_html()
    refs = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert refs, "no /static references found in index.html — parser broken?"
    missing = [r for r in refs if not re.search(r"\?v=\d[\w.]*$", r)]
    assert not missing, (
        f"static asset(s) without a ?v= tag (immutable caching would pin a "
        f"stale build for up to 7 days): {missing}")


def test_version_tags_are_consistent_for_changed_bundles():
    """The bundles we ship together must share ONE version tag (a half
    bumped index is how a stale ui-posts.js ends up next to a new ui-ops.js).
    Exception: deliberately frozen bundles keep their own tag (ui-ui.js)."""
    html = _index_html()
    refs = re.findall(r'/static/(ui-[\w-]+\.(?:js|css))\?v=([\w.]+)', html)
    by_tag: dict[str, set[str]] = {}
    for name, tag in refs:
        by_tag.setdefault(tag, set()).add(name)
    # the majority tag must cover every NON-frozen bundle
    from collections import Counter
    counts = Counter(t for _, t in refs)
    main_tag, _n = counts.most_common(1)[0]
    frozen = {"ui-ui.js", "ui-ui.css"}
    main_files = by_tag.get(main_tag, set())
    stale = [name for name, tag in refs if tag != main_tag
             and name not in frozen]
    assert not stale, f"bundles with a stale ?v= tag: {stale}"
    assert main_files, "main version tag missing"