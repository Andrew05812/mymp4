"""3.27.21 — rebuild of the self-made «frame + video» pairs (owner decision
03.01: keep the «frame + video» album format; rebuild historical pairs into
it). Covers candidate extraction, the per-pair verify+delete guard and the
bookkeeping reset (sent guard + dedup fingerprints + queue row)."""
from __future__ import annotations

import asyncio

from tests.test_3157_latency_publish import H, env  # noqa: F401

SRC = -1001759623953


class _Msg:
    def __init__(self, mid, video=False):
        self.id = mid
        self.message = "cap"
        self.entities = []
        if video:
            self.video = object()


def _seed_pair_row(db, qid=900, source=SRC, tg=14995, ids="[1351,1352]"):
    db.conn.execute(
        "INSERT OR REPLACE INTO queue"
        "(id, source_id, tg_msg_id, media_type, detected_at, enqueued_at,"
        " status, idempotency, delivered_msg_id, delivered_msg_ids)"
        " VALUES(?,?,?,?,?,?,'succeeded',?,2342,?)",
        (qid, source, tg, "video", 1.0, 1.0, f"{source}:{tg}", ids))
    db.conn.execute("INSERT OR IGNORE INTO sent(chat_id,msg_id) VALUES(?,?)",
                    (source, tg))
    db.conn.commit()


def test_frame_pair_candidates_only_two_element_pairs(env):  # noqa: F811
    from app.api.ops import _frame_pair_candidates
    db = env["db"]
    _seed_pair_row(db, qid=1, ids="[1351,1352]")
    # a source-album row (grouped_id set) must NOT be a frame pair
    db.conn.execute(
        "INSERT OR REPLACE INTO queue"
        "(id, source_id, tg_msg_id, grouped_id, media_type, detected_at,"
        " enqueued_at, status, idempotency, delivered_msg_ids)"
        " VALUES(2,?,999,77,'video',1,1,'succeeded','x','[1,2,3]')", (SRC,))
    # a single delivered message is not a pair either
    db.conn.execute(
        "INSERT OR REPLACE INTO queue"
        "(id, source_id, tg_msg_id, media_type, detected_at, enqueued_at,"
        " status, idempotency, delivered_msg_id, delivered_msg_ids)"
        " VALUES(3,?,998,'video',1,1,'succeeded','y',2342,'[2342]')", (SRC,))
    db.conn.commit()
    out = _frame_pair_candidates(db.conn, 10)
    assert [p["queue_id"] for p in out] == [1]
    assert out[0]["ids"] == [1351, 1352]
    assert out[0]["source_id"] == SRC
    assert out[0]["tg_msg_id"] == 14995


def test_frame_pair_candidates_exclude_rebuilt(env):  # noqa: F811
    """A successfully rebuilt row is a fresh two-element group again —
    without the exclusion list it would be torn down in an endless loop."""
    from app.api.ops import _frame_pair_candidates
    db = env["db"]
    _seed_pair_row(db, qid=1, ids="[1351,1352]")
    _seed_pair_row(db, qid=2, tg=14996, ids="[2418,2419]")
    db.conn.commit()
    assert len(_frame_pair_candidates(db.conn, 10)) == 2
    out = _frame_pair_candidates(db.conn, 10, exclude={1})
    assert [p["queue_id"] for p in out] == [2]


def test_rebuild_reset_clears_guards(env):  # noqa: F811
    from app.core.dedup import Fingerprint
    db = env["db"]
    _seed_pair_row(db, qid=7)
    db.content_register(Fingerprint(doc_id=555, size=123), 1351,
                        source_id=SRC)
    assert db.is_sent(SRC, 14995) is True
    db.dedup_forget([1351, 1352])
    assert db.content_dup(Fingerprint(doc_id=555, size=123)) is None
    db.rebuild_reset(7, SRC, 14995)
    assert db.is_sent(SRC, 14995) is False
    row = db.conn.execute(
        "SELECT status, delivered_msg_ids, delivered_msg_id FROM queue"
        " WHERE id=7").fetchone()
    assert row["status"] == "pending"
    assert row["delivered_msg_ids"] is None
    assert row["delivered_msg_id"] is None


class _FakeClient:
    def __init__(self, forum_msg_ids=(1351, 1352), src_exists=True,
                 video_like=True):
        self.deleted = []
        self.forum_msg_ids = forum_msg_ids
        self.src_exists = src_exists
        self.video_like = video_like

    async def get_messages(self, peer, ids=None):
        ids = list(ids or [])
        if peer == SRC:  # source chat
            if not self.src_exists:
                return [None]
            return [_Msg(14995)]
        # target chat
        out = []
        for mid in ids:
            if mid in self.forum_msg_ids:
                out.append(_Msg(mid, video=(self.video_like and mid == 1352)))
        return out

    async def delete_messages(self, peer, messages=None, **kw):
        self.deleted.append((peer, list(messages or [])))
        return _Msg(0)


def test_rebuild_one_pair_verify_then_delete():
    from app.api.ops import _rebuild_one_pair
    pair = {"queue_id": 1, "source_id": SRC, "tg_msg_id": 14995,
            "ids": [1351, 1352]}
    c = _FakeClient()
    st, why = asyncio.run(_rebuild_one_pair(c, pair, -1004202424528))
    assert (st, why) == ("deleted", "")
    assert c.deleted == [(-1004202424528, [1351, 1352])]


def test_rebuild_one_pair_skips_when_source_gone():
    from app.api.ops import _rebuild_one_pair
    pair = {"queue_id": 1, "source_id": SRC, "tg_msg_id": 14995,
            "ids": [1351, 1352]}
    c = _FakeClient(src_exists=False)
    st, _ = asyncio.run(_rebuild_one_pair(c, pair, -1004202424528))
    assert st == "skip_source_gone"
    assert c.deleted == []  # nothing deleted when we cannot rebuild


def test_rebuild_one_pair_never_deletes_non_video():
    from app.api.ops import _rebuild_one_pair
    pair = {"queue_id": 1, "source_id": SRC, "tg_msg_id": 14995,
            "ids": [1351, 1352]}
    c = _FakeClient(video_like=False)
    st, _ = asyncio.run(_rebuild_one_pair(c, pair, -1004202424528))
    assert st == "skip_not_video"
    assert c.deleted == []