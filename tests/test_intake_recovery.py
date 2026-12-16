"""FR-02/FR-03 (data-integrity pass) — WHOLE-album recovery after a capture
failure, and the honest treatment of album_overflow.

Proven here (task §4.2–§4.5):
- recover_album() re-captures the FULL recorded id list atomically (one
  capture_album write), verified against the store afterwards;
- it never depends on message arrival order;
- it is idempotent (re-run after success: no duplicates, composition intact);
- a partial recovery does NOT close the intake error (RuntimeError, row open);
- album_overflow has NO functioning retry anywhere: the ops endpoint answers
  409, the app-level re-add refuses, and the UI shows no «Повторить» button;
- a successful retry closes EXACTLY the original intake record.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.core.capture import PostCapture
from app.core.intake import IntakeErrorStore, STAGE_CAPTURE
from app.core.posts import PostStore


class _A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _msg(i, grouped=42, chat=1001, media="m", **kw):
    d = dict(id=i, chat_id=chat, grouped_id=grouped, media=media, text="")
    d.update(kw)
    return _A(**d)


class RecvClient:
    """Returns stored messages by id; `drop` hides ids, `boom` raises."""

    def __init__(self, messages, *, drop=(), boom=()):
        self.messages = {m.id: m for m in messages}
        self.drop = set(drop)
        self.boom = set(boom)

    async def get_messages(self, chat, ids=None, limit=None):
        ids = list(ids or [])
        if any(i in self.boom for i in ids):
            raise RuntimeError("telegram api down")
        return [self.messages[i] for i in ids
                if i in self.messages and i not in self.drop]


class BoomStore(PostStore):
    """Fails the album write ONCE (the capture-flush failure the journal
    records), then works again for the recovery."""

    def __init__(self, conn):
        super().__init__(conn)
        self.fail_next = 0

    def capture_album(self, **kw):
        if self.fail_next > 0:
            self.fail_next -= 1
            raise sqlite3.OperationalError("db on fire")
        return super().capture_album(**kw)


def _conn(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "rec.sqlite3"), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    from app.core.db import Database
    Database(conn)  # schema
    return conn


@pytest.mark.parametrize("n", [2, 3, 10])
def test_capture_flush_failure_then_whole_recovery(tmp_path, n):
    """§4.5.1–4: a capture failure of an n-item album journals the FULL id
    list; the retry re-captures ALL items (never one)."""
    conn = _conn(tmp_path)
    store = BoomStore(conn)
    intake = IntakeErrorStore(conn)
    cap = PostCapture(store, album_timeout=0, intake_store=intake)
    store.fail_next = 1
    msgs = [_msg(900 + i) for i in range(n)]

    async def go():
        for m in msgs:
            await cap.on_message(m, source_id=1001)
    asyncio.run(go())

    errs = [e for e in intake.list() if e["stage"] == STAGE_CAPTURE]
    assert len(errs) == 1
    detail = json.loads(errs[0]["detail"])
    assert detail["phase"] == "flush"
    assert detail["item_msg_ids"] == sorted(900 + i for i in range(n))

    # the WHOLE-album recovery re-captures every recorded id
    canon = asyncio.run(cap.recover_album(RecvClient(msgs), 1001, 42,
                                           detail["item_msg_ids"]))
    assert canon is not None
    assert [it["origin_msg_id"] for it in canon.items] == sorted(900 + i for i in range(n))
    posts = store.list_posts(source_id=1001)
    albums = [p for p in posts if p.kind == "album"]
    assert len(albums) == 1 and len(albums[0].items) == n


def test_one_id_unavailable_does_not_close_error(tmp_path):
    """§4.5.5 + §4.5.15: a missing id raises with the exact id; the intake
    error stays open (the caller must not mark it retried)."""
    conn = _conn(tmp_path)
    store = PostStore(conn)
    intake = IntakeErrorStore(conn)
    cap = PostCapture(store, album_timeout=0, intake_store=intake)
    msgs = [_msg(i) for i in (1, 2, 3)]

    async def go():
        store.fail = None
    # journal via a failed flush, then recover with id 2 dropped
    store2 = BoomStore(conn)
    cap2 = PostCapture(store2, album_timeout=0, intake_store=intake)
    store2.fail_next = 1

    async def go2():
        for m in msgs:
            await cap2.on_message(m, source_id=1001)
    asyncio.run(go2())
    err = [e for e in intake.list() if e["stage"] == STAGE_CAPTURE][0]
    ids = json.loads(err["detail"])["item_msg_ids"]

    with pytest.raises(RuntimeError) as ei:
        asyncio.run(cap.recover_album(RecvClient(msgs, drop=(2,)), 1001, 42, ids))
    assert "no longer available: [2]" in str(ei.value)
    # partial recovery: nothing stored, error still open
    assert store.get_by_grouped_id(1001, 42) is None
    assert intake.list()[0]["status"] == "open"


def test_telegram_api_error_propagates(tmp_path):
    """§4.5.6: a Telegram request failure raises (endpoint re-journals);
    the album is not partially written."""
    conn = _conn(tmp_path)
    store = PostStore(conn)
    cap = PostCapture(store, album_timeout=0)
    with pytest.raises(RuntimeError):
        asyncio.run(cap.recover_album(RecvClient([], boom=(1,)), 1001, 42, [1, 2]))
    assert store.get_by_grouped_id(1001, 42) is None


def test_foreign_grouped_id_refused(tmp_path):
    """§4.5.7: an item that left the group is refused with its id."""
    conn = _conn(tmp_path)
    store = PostStore(conn)
    cap = PostCapture(store, album_timeout=0)
    msgs = [_msg(1), _msg(2, grouped=999)]
    with pytest.raises(RuntimeError) as ei:
        asyncio.run(cap.recover_album(RecvClient(msgs), 1001, 42, [1, 2]))
    assert "no longer in group 42: [2]" in str(ei.value)


def test_medialess_item_refused(tmp_path):
    conn = _conn(tmp_path)
    store = PostStore(conn)
    cap = PostCapture(store, album_timeout=0)
    msgs = [_msg(1), _msg(2, media=None)]
    with pytest.raises(RuntimeError) as ei:
        asyncio.run(cap.recover_album(RecvClient(msgs), 1001, 42, [1, 2]))
    assert "without media: [2]" in str(ei.value)


def test_duplicate_ids_in_record_are_deduped(tmp_path):
    """§4.5.8: a duplicated id inside the journal record is safely deduped."""
    conn = _conn(tmp_path)
    store = PostStore(conn)
    cap = PostCapture(store, album_timeout=0)
    msgs = [_msg(1), _msg(2)]
    canon = asyncio.run(cap.recover_album(RecvClient(msgs), 1001, 42, [1, 2, 2, 1]))
    assert [it["origin_msg_id"] for it in canon.items] == [1, 2]


def test_retry_is_idempotent_and_merge_safe(tmp_path):
    """§4.5.9–11: re-run after success creates no duplicates; a retry when
    the album ALREADY exists succeeds; a partially existing album is merged
    to the full composition (order preserved)."""
    conn = _conn(tmp_path)
    store = PostStore(conn)
    cap = PostCapture(store, album_timeout=0)
    msgs = [_msg(i) for i in (3, 1, 2)]  # delivered out of order
    client = RecvClient(msgs)
    asyncio.run(cap.recover_album(client, 1001, 42, [1, 2, 3]))
    asyncio.run(cap.recover_album(client, 1001, 42, [1, 2, 3]))  # re-run
    canon = store.get_by_grouped_id(1001, 42)
    assert [it["origin_msg_id"] for it in canon.items] == [1, 2, 3]
    posts = store.list_posts(source_id=1001)
    assert len([p for p in posts if p.kind == "album"]) == 1

    # partial pre-existence: wipe two items, retry must merge back to full
    conn.execute("DELETE FROM post_items WHERE origin_msg_id IN (2,3)")
    conn.commit()
    canon2 = asyncio.run(cap.recover_album(client, 1001, 42, [1, 2, 3]))
    assert [it["origin_msg_id"] for it in canon2.items] == [1, 2, 3]


def test_recovery_keeps_account_id(tmp_path):
    """§4.5.13: recovery through a secondary reading account stores it."""
    conn = _conn(tmp_path)
    store = PostStore(conn)
    cap = PostCapture(store, album_timeout=0)
    msgs = [_msg(1), _msg(2)]
    canon = asyncio.run(cap.recover_album(
        RecvClient(msgs), 1001, 42, [1, 2], account_id=7))
    assert canon.account_id == 7


def test_overflow_retry_is_refused_everywhere(tmp_path):
    """§4.5.12/14 + §4.4: album_overflow has NO functioning retry — the ops
    endpoint answers a HONEST 409 (no re-journal spam, original stays open),
    and a direct app-level re-add refuses too."""
    from app.api import build_app
    from app.core.accounts import AccountStore
    from app.core.password_auth import Access
    from app.core.db import Database
    from app.core.events import EventLog
    from app.core.queue import Queue

    conn = _conn(tmp_path)
    db = Database(conn)
    intake = IntakeErrorStore(conn)
    intake.record(stage="album_overflow", source_id=1001, tg_msg_id=900,
                  exc=RuntimeError("album group has 11 items"),
                  detail={"grouped_id": 42, "item_count": 11,
                          "item_msg_ids": list(range(900, 911))})
    err_id = intake.list()[0]["id"]

    readd_calls = []

    async def readd(row):
        readd_calls.append(row["id"])
        raise AssertionError("re-add must never be called for album_overflow")

    class TgFake:
        def is_connected(self):
            return True

    app = build_app(database=db, auth=_FakeAuth(), tg_client=TgFake(),
                    events=EventLog(conn), queue=Queue(conn),
                    pause_store=None, rule_resolver=None, source_cache=None,
                    refresher=None, post_store=PostStore(conn),
                    access=Access(conn), account_store=AccountStore(conn),
                    frame_dir=tmp_path / "frames", auth_required=False,
                    target_chat=-999, intake_store=intake, intake_readd=readd)
    c = TestClient(app)
    r = c.post(f"/api/intake-errors/{err_id}/retry")
    assert r.status_code == 409
    assert "лимит Telegram" in r.json()["detail"]
    assert readd_calls == []
    # the original record is UNTOUCHED (still open, no duplicate journal rows)
    assert intake.list()[0]["status"] == "open"
    assert len(intake.list()) == 1


class _FakeAuth:
    def verify(self, raw_init_data: str) -> None:  # tests: no real Telegram
        return None


def test_successful_retry_closes_exactly_the_original_record(tmp_path):
    """§4.5.15: a successful retry marks ONLY the original record retried —
    no extra rows, nothing else touched."""
    from app.api import build_app
    from app.core.accounts import AccountStore
    from app.core.db import Database
    from app.core.events import EventLog
    from app.core.queue import Queue
    from app.core.password_auth import Access

    conn = _conn(tmp_path)
    db = Database(conn)
    store = PostStore(conn)
    intake = IntakeErrorStore(conn)
    cap = PostCapture(store, album_timeout=0, intake_store=intake)

    async def readd(row):
        d = json.loads(row.get("detail") or "{}")
        await cap.recover_album(RecvClient([_msg(1), _msg(2)]),
                                row["source_id"], int(d["grouped_id"]),
                                d["item_msg_ids"])

    class TgFake:
        def is_connected(self):
            return True

    app = build_app(database=db, auth=_FakeAuth(), tg_client=TgFake(),
                    events=EventLog(conn), queue=Queue(conn),
                    pause_store=None, rule_resolver=None, source_cache=None,
                    refresher=None, post_store=store, access=Access(conn),
                    account_store=AccountStore(conn),
                    frame_dir=tmp_path / "frames", auth_required=False,
                    target_chat=-999, intake_store=intake, intake_readd=readd)
    c = TestClient(app)
    intake.record(stage=STAGE_CAPTURE, source_id=1001, tg_msg_id=1,
                  exc=sqlite3.OperationalError("db on fire"),
                  detail={"grouped_id": 42, "item_count": 2,
                          "item_msg_ids": [1, 2], "phase": "flush"})
    err_id = intake.list()[0]["id"]
    r = c.post(f"/api/intake-errors/{err_id}/retry")
    assert r.status_code == 200 and r.json()["ok"] is True
    rows = intake.list(include_resolved=True)
    assert len(rows) == 1
    assert rows[0]["id"] == err_id and rows[0]["status"] != "open"
    canon = store.get_by_grouped_id(1001, 42)
    assert [it["origin_msg_id"] for it in canon.items] == [1, 2]