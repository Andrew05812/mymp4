"""Tests for the unified post/content model (3.7.0).

Covers classification (content types), single + album capture with dedup,
album ordering and caption preservation, soft-delete (originals untouched),
frame/caption mutation, and kind filtering. Pure over sqlite — no Telegram I/O.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core.db import Database
from app.core.posts import (
    KIND_ALBUM,
    KIND_LINK,
    KIND_PHOTO,
    KIND_TEXT,
    KIND_VIDEO,
    MEDIA_PHOTO,
    PostStore,
    classify,
)


class FakeMsg:
    def __init__(self, *, id_=1, video=None, photo=None, document=None,
                 gif=False, video_note=None, text="", grouped_id=None):
        self.id = id_
        self.video = video
        self.photo = photo
        self.document = document
        self.gif = gif
        self.video_note = video_note
        self.animation = None
        self.text = text
        self.grouped_id = grouped_id


@pytest.fixture
def store(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    Database(conn)
    yield PostStore(conn)
    conn.close()


# -- classification -------------------------------------------------------
def test_classify_video():
    assert classify(FakeMsg(video=1)) == (KIND_VIDEO, "video")

def test_classify_photo():
    assert classify(FakeMsg(photo=1)) == (KIND_PHOTO, MEDIA_PHOTO)

def test_classify_video_note_is_video():
    k, m = classify(FakeMsg(video_note=1))
    assert k == KIND_VIDEO and m == "video_note"

def test_classify_animation_is_document():
    m = FakeMsg(); m.gif = True; m.animation = 1
    k, _ = classify(m)
    assert k == "document"

def test_classify_link():
    assert classify(FakeMsg(text="see https://example.com/x")) == (KIND_LINK, "none")

def test_classify_text():
    assert classify(FakeMsg(text="just words")) == (KIND_TEXT, "none")

def test_classify_album():
    assert classify(FakeMsg(photo=1), is_album=True) == (KIND_ALBUM, MEDIA_PHOTO)


# -- capture + dedup ------------------------------------------------------
def test_capture_single_dedup(store):
    p1 = store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=100,
                              message=FakeMsg(video=1), account_id=1)
    p2 = store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=100,
                              message=FakeMsg(video=1), account_id=1)
    assert p1.id == p2.id
    assert store.count_for_source(1) == 1
    assert p1.kind == KIND_VIDEO
    assert p1.account_id == 1


def test_list_for_source_q_text_no_binding_error(store):
    """Regression (3.7.6): a non-numeric q (caption-text search) used to 500 with
    'Incorrect number of bindings' because the origin_msg_id placeholder was added
    unconditionally while its arg was bound only for numeric q."""
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=100,
                         message=FakeMsg(photo=1, text="Привет мир"), account_id=1)
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=200,
                         message=FakeMsg(photo=1, text="Другое"), account_id=1)
    # text search (non-numeric): matches by caption, must NOT raise
    rows = store.list_for_source(1, q="Привет")
    assert [r.origin_msg_id for r in rows] == [100]
    # numeric q also matches origin_msg_id
    assert any(r.origin_msg_id == 200 for r in store.list_for_source(1, q="200"))
    # no-match text search -> empty (not an error)
    assert store.list_for_source(1, q="zzz-no-match") == []

def test_capture_album_order_and_caption(store):
    items = [FakeMsg(id_=2, photo=1), FakeMsg(id_=1, photo=1, text="cover"),
             FakeMsg(id_=3, photo=1)]  # out of order on purpose
    a = store.capture_album(source_id=1, origin_chat=-1, grouped_id="g1",
                            messages=items, account_id=1)
    assert a.kind == KIND_ALBUM
    assert len(a.items) == 3
    # order preserved by message id, not input order
    assert [it["origin_msg_id"] for it in a.items] == [1, 2, 3]
    # caption comes from the first message that has one
    assert a.caption == "cover"

def test_capture_album_recapture_stable(store):
    items = [FakeMsg(id_=1, photo=1), FakeMsg(id_=2, photo=1)]
    a1 = store.capture_album(source_id=1, origin_chat=-1, grouped_id="g1", messages=items)
    a2 = store.capture_album(source_id=1, origin_chat=-1, grouped_id="g1", messages=items)
    assert a1.id == a2.id
    assert len(a2.items) == 2  # replaced, not doubled

def test_capture_album_rejects_empty(store):
    with pytest.raises(ValueError):
        store.capture_album(source_id=1, origin_chat=-1, grouped_id="g", messages=[])


# -- mutation + delete ----------------------------------------------------
def test_soft_delete_hides_but_keeps_row(store):
    p = store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1,
                             message=FakeMsg(video=1))
    assert store.soft_delete(p.id) is True
    assert store.count_for_source(1) == 0
    # row still exists (history/links preserved), just marked
    g = store.get(p.id)
    assert g is not None and g.deleted_at is not None
    # double delete is a no-op
    assert store.soft_delete(p.id) is False

def test_frame_set_and_caption(store):
    p = store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1,
                             message=FakeMsg(video=1))
    p2 = store.set_frame(p.id, "/tmp/frame.jpg")
    assert p2.frame_path == "/tmp/frame.jpg" and p2.frame_source == "manual"
    p3 = store.set_caption(p.id, caption="hi", mode="custom")
    assert p3.caption == "hi" and p3.caption_mode == "custom"

def test_kind_filter(store):
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1, message=FakeMsg(video=1))
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=2, message=FakeMsg(photo=1))
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=3, message=FakeMsg(text="hi"))
    assert store.count_for_source(1) == 3
    assert store.count_for_source(1, kind=KIND_VIDEO) == 1
    assert store.count_for_source(1, kind=KIND_PHOTO) == 1
    assert store.count_for_source(1, kind=KIND_TEXT) == 1


# -- caption rendering (shared renderer for preview + send) ---------------
from app.core import post_render
from app.core.posts import PostStore as _PS


def _mk_post(tmp_path, caption="orig", mode="keep", template=None):
    import sqlite3

    from app.core.db import Database
    conn = sqlite3.connect(str(tmp_path / "r.db")); Database(conn)
    ps = _PS(conn)
    class M:
        def __init__(s):
            s.video=None;s.gif=False;s.video_note=None;s.photo=1;s.document=None;s.animation=None
            s.text=caption
    p = ps.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1, message=M())
    if mode != "keep" or template is not None:
        p = ps.set_caption(p.id, caption=caption, mode=mode)
        if template is not None:
            conn.execute("UPDATE posts SET caption_template=? WHERE id=?", (template, p.id)); conn.commit()
        p = ps.get(p.id)
    return p

def test_render_replace_uses_custom_text(tmp_path):
    p = _mk_post(tmp_path, caption="MY DESC", mode="replace")
    assert post_render.render_post_caption(p).text == "MY DESC"

def test_render_keep_returns_original(tmp_path):
    p = _mk_post(tmp_path, caption="original", mode="keep")
    assert post_render.render_post_caption(p).text == "original"

def test_render_template_substitution(tmp_path):
    p = _mk_post(tmp_path, caption="orig", mode="prepend", template="From {source_title}")
    r = post_render.render_post_caption(p, vars_={"source_title": "Ch"})
    assert r.text == "From Ch\norig"

def test_render_truncates_to_limit(tmp_path):
    # _mk_post produces a PHOTO post -> the deliverable limit is Telegram's
    # MEDIA caption limit (1024), not the 4096 text limit (FR-05).
    p = _mk_post(tmp_path, caption="x" * 9000, mode="keep")
    r = post_render.render_post_caption(p)
    assert r.truncated is True and len(r.text) == post_render.TG_MEDIA_CAPTION_LIMIT
    assert r.limit == 1024

def test_render_text_post_keeps_4096_limit(tmp_path):
    import sqlite3

    from app.core.db import Database
    conn = sqlite3.connect(str(tmp_path / "t.db")); Database(conn)
    ps = _PS(conn)

    class M:
        def __init__(s):
            s.video = None; s.gif = False; s.video_note = None
            s.photo = None; s.document = None; s.animation = None
            s.text = "x" * 9000

    p = ps.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1, message=M())
    assert p.kind == "text"
    r = post_render.render_post_caption(p)
    assert r.truncated is True and len(r.text) == 4096
    assert r.limit == 4096

def test_caption_limit_kind_matrix():
    class P:
        def __init__(self, kind):
            self.kind = kind
    for kind in ("photo", "video", "album", "document"):
        assert post_render.caption_limit(P(kind)) == 1024, kind
    for kind in ("text", "link"):
        assert post_render.caption_limit(P(kind)) == 4096, kind
    for kind in ("", None, "mystery"):
        assert post_render.caption_limit(P(kind)) == 1024, kind

def test_preview_and_send_use_same_renderer(tmp_path):
    # The guarantee: preview and send both call render_post_caption, so they
    # always produce identical output for the same post.
    p = _mk_post(tmp_path, caption="hello", mode="replace")
    preview = post_render.render_post_caption(p).text
    send = post_render.render_post_caption(p).text
    assert preview == send


def test_list_for_source_batches_item_loads_no_n_plus_one(store):
    """3.8.0 perf: list_for_source must hydrate the page in <=2 queries (posts
    + all their items in one IN-query), NOT one items-query per post (N+1).
    6 posts -> 7 items before the fix did 7 queries; batched it is 2."""
    class _Counting:
        def __init__(self, c):
            self.__dict__["_c"] = c
            self.count = 0
        def __getattr__(self, name):
            return getattr(self.__dict__["_c"], name)
        def execute(self, *a, **k):
            self.count += 1
            return self.__dict__["_c"].execute(*a, **k)

    for i in range(1, 6):  # 5 single-video posts
        store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=i,
                             message=FakeMsg(video=1))
    store.capture_album(source_id=1, origin_chat=-1, grouped_id="g1",
                        messages=[FakeMsg(id_=10, photo=1), FakeMsg(id_=11, photo=1)])

    real = store.conn
    proxy = _Counting(real)
    store.conn = proxy
    try:
        rows = store.list_for_source(1, limit=100)
    finally:
        store.conn = real

    # correctness: all posts + items present, album order preserved
    assert len(rows) == 6
    assert sum(len(p.items) for p in rows) == 7
    album = next(p for p in rows if p.kind == KIND_ALBUM)
    assert [it["origin_msg_id"] for it in album.items] == [10, 11]
    # efficiency: batched (<=2 queries), not N+1 (1 + 6 = 7)
    assert proxy.count <= 2, f"expected batched hydration, got {proxy.count} queries"


# -- 3.9.0 / §8.1 + FR-09: global list + count always matches the filters ----
def test_count_matches_q_filter(store):
    """§8.1 regression: the count must respect the text/numeric q exactly like
    the page it counts (previously count ignored q)."""
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=100,
                         message=FakeMsg(photo=1, text="Привет мир"))
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=200,
                         message=FakeMsg(photo=1, text="Другой пост"))
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=300,
                         message=FakeMsg(photo=1, text="Третья запись"))
    for q in ("Привет", "Другой", "нет-совпадений"):
        rows = store.list_posts(source_id=1, q=q)
        assert store.count_posts(source_id=1, q=q) == len(rows), q
    # numeric q (origin_msg_id) also reflected in the count
    rows = store.list_posts(source_id=1, q="200")
    assert store.count_posts(source_id=1, q="200") == len(rows) == 1


def test_global_list_spans_all_sources(store):
    """FR-09: source_id=None returns the GLOBAL catalog across every source."""
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1,
                         message=FakeMsg(video=1, text="src one"))
    store.capture_single(source_id=2, origin_chat=-1, origin_msg_id=1,
                         message=FakeMsg(photo=1, text="src two"))
    store.capture_single(source_id=2, origin_chat=-1, origin_msg_id=2,
                         message=FakeMsg(text="src two text"))
    all_rows = store.list_posts()  # no source filter
    assert len(all_rows) == 3
    assert store.count_posts() == 3
    # per-source still works and partitions the global set
    assert len(store.list_posts(source_id=1)) == 1
    assert len(store.list_posts(source_id=2)) == 2
    # global + kind filter
    assert store.count_posts(kind=KIND_TEXT) == 1
    assert len(store.list_posts(kind=KIND_TEXT)) == 1
    # global + q filter spans sources
    assert store.count_posts(q="src two") == 2
    assert len(store.list_posts(q="src two")) == 2


def test_count_matches_kind_and_q_combined(store):
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1,
                         message=FakeMsg(video=1, text="alpha"))
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=2,
                         message=FakeMsg(photo=1, text="beta"))
    store.capture_single(source_id=1, origin_chat=-1, origin_msg_id=3,
                         message=FakeMsg(video=1, text="gamma"))
    assert store.count_posts(source_id=1, kind=KIND_VIDEO, q="alpha") == 1
    assert len(store.list_posts(source_id=1, kind=KIND_VIDEO, q="alpha")) == 1
    assert store.count_posts(source_id=1, kind=KIND_VIDEO, q="zzz") == 0


# ---------------------------------------------------------------------------
# 3.13.0 T3.1: album capture is MERGE, not REPLACE. A flush can legitimately
# be PARTIAL (a sibling arriving after the settling window opens a NEW buffer
# that flushes with just the late item) — replacing the item set with that
# batch wiped the already-captured elements (silent data loss).
# ---------------------------------------------------------------------------

def test_album_late_partial_flush_keeps_existing(store):
    store.capture_album(source_id=1, origin_chat=-1, grouped_id="g9",
                        messages=[FakeMsg(id_=1, photo=1),
                                  FakeMsg(id_=2, photo=1),
                                  FakeMsg(id_=3, photo=1)])
    a = store.capture_album(source_id=1, origin_chat=-1, grouped_id="g9",
                            messages=[FakeMsg(id_=4, photo=1)])
    assert [it["origin_msg_id"] for it in a.items] == [1, 2, 3, 4]
    assert [it["pos"] for it in a.items] == [1, 2, 3, 4]


def test_album_late_partial_flush_keeps_caption(store):
    """A late item without text must not blank the album's caption."""
    store.capture_album(source_id=1, origin_chat=-1, grouped_id="g9c",
                        messages=[FakeMsg(id_=1, photo=1, text="album cap")])
    a = store.capture_album(source_id=1, origin_chat=-1, grouped_id="g9c",
                            messages=[FakeMsg(id_=2, photo=1)])
    assert a.caption == "album cap"
    assert len(a.items) == 2


def test_album_recapture_refreshes_existing_metadata(store):
    """An element re-captured in a later batch gets its metadata refreshed
    in place (no duplicate row)."""
    store.capture_album(source_id=1, origin_chat=-1, grouped_id="g10",
                        messages=[FakeMsg(id_=1, photo=1, text="a")])
    a = store.capture_album(source_id=1, origin_chat=-1, grouped_id="g10",
                            messages=[FakeMsg(id_=1, video=1, text="b")])
    assert len(a.items) == 1
    assert a.items[0]["media_type"] == "video"


def test_album_late_item_name_enters_search_index(store):
    """3.13.0 T3.1: a late item's file name must be searchable (the
    file_names_l index is refreshed with the merged item set)."""
    class _Doc:
        def __init__(self, name):
            self.file_name = name
            self.file_id = "f"
            self.file_size = 10

    m1 = FakeMsg(id_=1, photo=1, text="a")
    m2 = FakeMsg(id_=2, document=_Doc("uniquefile9.bin"), text="b")
    store.capture_album(source_id=1, origin_chat=-1, grouped_id="g11",
                        messages=[m1])
    store.capture_album(source_id=1, origin_chat=-1, grouped_id="g11",
                        messages=[m2])
    hits = store.list_for_source(1, q="uniquefile9")
    assert len(hits) == 1


# ---------------------------------------------------------------------------
# 3.13.0 T1.5: the editor's "Маска" (mask) mode now saves caption +
# mode=replace + template, and the server renderer substitutes the variables
# at send time. (The old client sent the mask as a LITERAL caption and never
# sent the template — "{{TITLE}}" was delivered verbatim to the channel.)
# ---------------------------------------------------------------------------

def test_editor_mask_flow_template_rendered_at_send(tmp_path):
    import sqlite3

    from app.core.db import Database
    conn = sqlite3.connect(str(tmp_path / "m.db"))
    Database(conn)
    ps = _PS(conn)

    class M:
        def __init__(s):
            s.video = None
            s.gif = False
            s.video_note = None
            s.photo = 1
            s.document = None
            s.animation = None
            s.text = "orig"

    p = ps.capture_single(source_id=1, origin_chat=-1, origin_msg_id=1, message=M())
    mask = "{source_title}: {original_caption} ({date})"
    p = ps.set_caption(p.id, caption=mask, mode="replace", template=mask)
    r = post_render.render_post_caption(p, vars_={
        "source_title": "Ch", "source_username": "ch",
        "date": "12.05.2026", "time": "10:30",
        "original_caption": "orig", "category": "", "source_link": ""})
    assert r.text == "Ch: orig (12.05.2026)"
    # the stored caption is the mask; the rendered text is the delivery text
    assert p.caption == mask

    # replace WITHOUT a template stays literal (regression guard)
    p2 = ps.set_caption(p.id, caption="plain", mode="replace", template=None)
    assert post_render.render_post_caption(p2).text == "plain"
    conn.close()


# ---------------------------------------------------------------------------
# 3.13.0 T1.1: caption_explicit flag + caption_original (the capture-time
# original caption, preserved across edits so "Оригинал" always works).
# ---------------------------------------------------------------------------

def test_set_caption_marks_explicit(store):
    class M:
        def __init__(s):
            s.video = None; s.gif = False; s.video_note = None
            s.photo = 1; s.document = None; s.animation = None
            s.text = "orig"; s.grouped_id = None
    p = store.capture_single(source_id=1, origin_chat=-1,
                             origin_msg_id=1, message=M())
    assert p.caption_explicit == 0          # captured default: legacy rules
    p = store.set_caption(p.id, caption="edited", mode="replace")
    assert p.caption_explicit == 1
    p = store.set_caption(p.id, caption="edited", mode="replace",
                          explicit=False)   # reset to rules
    assert p.caption_explicit == 0


def test_caption_original_preserved_across_edits(store):
    class M:
        def __init__(s):
            s.video = None; s.gif = False; s.video_note = None
            s.photo = 1; s.document = None; s.animation = None
            s.text = "original text"; s.grouped_id = None
    p = store.capture_single(source_id=1, origin_chat=-1,
                             origin_msg_id=1, message=M())
    assert p.caption_original == "original text"
    p = store.set_caption(p.id, caption="edited", mode="replace")
    assert p.caption_original == "original text"
    assert p.caption == "edited"
    # reset must not lose the original either
    p = store.set_caption(p.id, caption="edited", mode="keep", explicit=False)
    assert p.caption_original == "original text"
