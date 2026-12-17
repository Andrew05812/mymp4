"""FR-06 (correctness pass) — meta_json stays in lockstep with post_items on
EVERY capture_album() call, including late partial merges.

Regression that motivated these tests: a late batch merged into the canonical
post refreshed post_items but NOT posts.meta_json — the route preview then
could not see a forbidden element the processor would refuse (preview and
send diverged).

All assertions read the REAL SQLite rows / PostStore reads, not local objects.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from app.core.db import Database
from app.core.posts import PostStore


class _F:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _M:
    """Album item with REAL video metadata (name/mime per item)."""

    def __init__(self, mid, *, name="a.mp4", mime="video/mp4", text=""):
        self.id = mid
        self.text = text
        self.video = _F(duration=90, size=1000 + mid, w=1920, h=1080,
                        file_name=name, mime_type=mime)
        self.photo = None
        self.document = None
        self.gif = False
        self.video_note = None
        self.animation = None
        self.grouped_id = 42


def _conn(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "mm.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    Database(conn)
    return conn


def _items(conn, post_id):
    return [int(r[0]) for r in conn.execute(
        "SELECT origin_msg_id FROM post_items WHERE post_id=? ORDER BY pos",
        (post_id,))]


def _meta(conn, post_id):
    raw = conn.execute("SELECT meta_json FROM posts WHERE id=?",
                       (post_id,)).fetchone()[0]
    assert raw, "meta_json must never be empty after a capture"
    return json.loads(raw)


def test_a_merge_metadata(tmp_path):
    """Batch1={101,102}, batch2={102,103}: ONE post, ALL three in
    post_items AND meta_json.items, ordered, nothing lost."""
    conn = _conn(tmp_path)
    st = PostStore(conn)
    p = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(102), _M(101)])
    assert _items(conn, p.id) == [101, 102]
    assert [it["msg_id"] for it in _meta(conn, p.id)["items"]] == [101, 102]

    p2 = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                          messages=[_M(103), _M(102)])
    assert p2.id == p.id  # one post, canonical identity kept
    assert _items(conn, p.id) == [101, 102, 103]
    m = _meta(conn, p.id)
    assert [it["msg_id"] for it in m["items"]] == [101, 102, 103]
    by_id = {it["msg_id"]: it for it in m["items"]}
    assert by_id[101]["size"] == 1101 and by_id[101]["mime"] == "video/mp4"
    assert by_id[102]["duration"] == 90
    assert by_id[103]["size"] == 1103


def test_b_late_forbidden_element_is_visible_to_preview(tmp_path):
    """101/102 = video/mp4, late 103 = .exe under a video/*-only filter:
    after the merge the STORED metadata exposes the violation and the real
    rules album check refuses it — preview and send see the same thing."""
    conn = _conn(tmp_path)
    st = PostStore(conn)
    from app.core.db import Database as _D  # noqa: F401 (schema helper)
    st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                     messages=[_M(101), _M(102)])
    st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                     messages=[_M(103, name="evil.exe",
                                  mime="application/x-msdownload")])
    m = _meta(conn, st.get_by_grouped_id(1001, 42).id)
    assert [it["msg_id"] for it in m["items"]] == [101, 102, 103]

    from app.core import rules
    cfg = rules.RuleConfig(file_mimes="video/*")
    pos, msg_id, why = rules.album_item_violations(cfg, m["items"])
    assert pos == 3 and msg_id == 103 and "MIME" in why

    # route-preview (the REAL endpoint) refuses the legacy route with the
    # exact element; the album is not "compatible" anywhere.
    from fastapi.testclient import TestClient

    from app.api import build_app
    from app.core.accounts import AccountStore
    from app.core.auth import TelegramAuth
    from app.core.events import EventLog
    from app.core.password_auth import Access
    from app.core.queue import Queue
    cat = Database(conn).create_category("C1", topic_id=7, min_seconds=0) \
        if not conn.execute("SELECT 1 FROM categories").fetchone() else \
        conn.execute("SELECT id FROM categories LIMIT 1").fetchone()[0]
    conn.execute("INSERT OR REPLACE INTO sources(channel_id, category_id) "
                 "VALUES (1001, ?)", (cat,))
    conn.execute(
        "INSERT OR REPLACE INTO category_settings(category_id, file_mimes) "
        "VALUES (?, 'video/*')", (cat,))
    conn.commit()

    class TgFake:
        def is_connected(self):
            return True

    app = build_app(database=Database(conn), auth=TelegramAuth(
        bot_tokens=["TEST:BOT"], owner_id=1, max_age_seconds=3600),
        tg_client=TgFake(), events=EventLog(conn), queue=Queue(conn),
        pause_store=None, rule_resolver=rules.RuleResolver(conn),
        source_cache=None, refresher=None, post_store=st,
        access=Access(conn), account_store=AccountStore(conn),
        frame_dir=tmp_path / "frames", auth_required=False)
    import hashlib
    import hmac
    import time as _t
    from urllib.parse import urlencode
    data = {"user": '{"id":1}', "auth_date": str(int(_t.time()))}
    secret = hmac.new(b"WebAppData", b"TEST:BOT", hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    c = TestClient(app)
    r = c.post("/api/topics/route-preview",
               json={"post_id": m and st.get_by_grouped_id(1001, 42).id},
               headers={"X-Init-Data": urlencode(data)})
    assert r.status_code == 200
    d = r.json()
    assert d["album_violation"]["pos"] == 3
    assert d["album_violation"]["msg_id"] == 103
    assert d["legacy"]["allowed"] is False
    assert "элемент альбома №3" in d["legacy"]["reason"]
    assert d["route"] == []  # no Topic is considered compatible


def test_c_out_of_order_batches_keep_canonical_anchor(tmp_path):
    """First batch [105,106] creates the post (anchor 105); the late batch
    [101..104] must NOT move the anchor and must not duplicate anything."""
    conn = _conn(tmp_path)
    st = PostStore(conn)
    p = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(106), _M(105)])
    assert p.origin_msg_id == 105
    p2 = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                          messages=[_M(i) for i in (104, 103, 102, 101)])
    assert p2.id == p.id
    row = conn.execute("SELECT origin_msg_id FROM posts WHERE id=?",
                       (p.id,)).fetchone()
    assert int(row[0]) == 105  # anchor identity from the posts ROW
    m = _meta(conn, p.id)
    assert [it["msg_id"] for it in m["items"]] == [101, 102, 103, 104, 105, 106]
    assert m["anchor"]["size"] == 1000 + 105  # the CANONICAL item's metadata
    # items order == post_items.pos order (msg-id order) — already asserted
    assert _items(conn, p.id) == [101, 102, 103, 104, 105, 106]


def test_c2_late_batch_cannot_pass_foreign_metadata_as_anchor(tmp_path):
    """If the anchor's own metadata is not recoverable, anchor is an honest
    None — never the late batch's smallest-id metadata."""
    conn = _conn(tmp_path)
    st = PostStore(conn)
    p = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(105, name="anchor.mp4")])
    # simulate losing the anchor's stored metadata but keeping the item
    conn.execute(
        "UPDATE posts SET meta_json=? WHERE id=?",
        (json.dumps({"anchor": None,
                     "items": [{"msg_id": 105, "duration": None,
                                "size": None, "width": None, "height": None,
                                "file_name": None, "mime": None,
                                "unknown": True}]}), p.id))
    conn.commit()
    st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                     messages=[_M(101, name="late.mp4")])
    m = _meta(conn, p.id)
    # anchor 105 has no recoverable metadata -> honest unknown, NOT 101's
    assert m["anchor"] is None
    assert [it["msg_id"] for it in m["items"]] == [101, 105]
    assert m["items"][1]["unknown"] is True  # 105 kept honest, item 101 real


def test_d_repeated_capture_is_idempotent(tmp_path):
    conn = _conn(tmp_path)
    st = PostStore(conn)
    p = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(1), _M(2)])
    for _ in range(2):
        st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(2), _M(1)])
    n_items = conn.execute(
        "SELECT COUNT(*) FROM post_items WHERE post_id=?", (p.id,)).fetchone()[0]
    assert n_items == 2
    m = _meta(conn, p.id)
    assert [it["msg_id"] for it in m["items"]] == [1, 2]
    assert len(m["items"]) == 2  # no metadata growth
    assert json.loads(conn.execute(
        "SELECT meta_json FROM posts WHERE id=?", (p.id,)).fetchone()[0])


def test_e_transaction_failure_leaves_no_partial_post(tmp_path):
    """A failure while rebuilding meta_json rolls the ENTIRE merge back:
    the previously committed state survives untouched, and a retry safely
    completes."""
    conn = _conn(tmp_path)

    class FlakyStore(PostStore):
        fail = True

        def _rebuild_meta_json(self, post_id, batch_msgs):
            if self.fail:
                raise sqlite3.OperationalError("disk on fire")
            super()._rebuild_meta_json(post_id, batch_msgs)

    st = FlakyStore(conn)
    st.fail = False  # the FIRST capture must commit (the baseline state)
    p = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(101), _M(102)])  # committed
    before_items = _items(conn, p.id)
    before_meta = _meta(conn, p.id)

    st.fail = True
    with pytest.raises(sqlite3.OperationalError):
        st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=[_M(103)])
    # nothing partial: the old composition AND its metadata are intact
    assert _items(conn, p.id) == before_items == [101, 102]
    assert _meta(conn, p.id) == before_meta
    # the retry completes fully (no leftover transaction state)
    st.fail = False
    p2 = st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                          messages=[_M(103)])
    assert p2.id == p.id
    assert _items(conn, p.id) == [101, 102, 103]
    assert [it["msg_id"] for it in _meta(conn, p.id)["items"]] == [101, 102, 103]
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"