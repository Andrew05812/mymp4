"""FINAL TRANSACTION OWNERSHIP PASS — every component finishes ONLY the
transactional scope it owns.

The contract (app/core/tx.py::AtomicOp):

- a store operation wraps its writes in a SAVEPOINT and never calls a
  global commit()/rollback();
- no outer transaction  -> the top-level RELEASE commits the operation;
- inside a caller's open transaction -> the savepoint nests: the outer
  transaction stays open on success AND on failure; the caller alone
  commits or rolls it back (together with the operation's changes);
- if the savepoint cleanup itself fails, there is NO global-rollback
  fallback — both errors surface chained and the connection is untrusted.

Every test verifies the ACTUAL database state through an INDEPENDENT
second connection, not only the in-connection view.
"""
from __future__ import annotations

import os
import sqlite3
import time

import pytest

from app.core.db import Database
from app.core.intake import IntakeErrorStore
from app.core.posts import PostStore
from app.core.tx import AtomicOp


class _Msg:
    def __init__(self, i: int):
        self.id = i
        self.text = None
        self.date = time.time()
        self.chat_id = 1001
        self.media = f"m{i}"
        self.gif = False
        self.video = None
        self.video_note = None
        self.animation = None
        self.photo = None
        self.document = None
        self.grouped_id = None


class FlakyConn:
    """Delegates to a real connection; injects an exception on the Nth
    execute() whose SQL contains `fail_on`, and SPYS on global
    rollback() (it must never be called by ownership-safe code)."""

    def __init__(self, inner, fail_on: str, hit: int = 1):
        self._inner = inner
        self._fail_on = fail_on
        self._hit = hit
        self.hits = 0
        self.global_rollbacks = 0
        self.global_commits = 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def execute(self, sql, *a, **kw):
        if self._fail_on in sql:
            self.hits += 1
            if self.hits == self._hit:
                raise sqlite3.OperationalError(
                    "injected: " + self._fail_on[:40])
        return self._inner.execute(sql, *a, **kw)

    def rollback(self):
        self.global_rollbacks += 1
        return self._inner.rollback()

    def commit(self):
        self.global_commits += 1
        return self._inner.commit()


@pytest.fixture()
def env(tmp_path):
    path = os.path.join(str(tmp_path), "own.sqlite3")
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    Database(conn)

    def second():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c

    yield {"conn": conn, "path": path, "second": second,
           "posts": PostStore(conn), "intake": IntakeErrorStore(conn)}
    conn.close()


def _foreign(conn, name="FOREIGN", cid=5):
    conn.execute(
        "INSERT INTO categories(id, name, topic_id, min_seconds) "
        "VALUES (?, ?, 1, 0)", (cid, name,))
    assert conn.in_transaction == 1


def _seen(second, table):
    c = second()
    try:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        c.close()


def _two(env):
    return [_Msg(101), _Msg(102)]


# ---------------------------------------------------------------- A -------
def test_a_clean_capture_is_durable(env):
    """No outer transaction: the top-level RELEASE commits — the result is
    visible to a NEW connection and nothing stays open."""
    conn, second = env["conn"], env["second"]
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=42, messages=_two(env))
    assert conn.in_transaction == 0
    s = second()
    try:
        assert s.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
        items = [r[0] for r in s.execute(
            "SELECT origin_msg_id FROM post_items WHERE post_id=? "
            "ORDER BY pos", (post.id,))]
        assert items == [101, 102]
        prow = s.execute("SELECT file_names_l, meta_json FROM posts "
                         "WHERE id=?", (post.id,)).fetchone()
        meta = __import__("json").loads(prow["meta_json"])
        assert [it["msg_id"] for it in meta["items"]] == [101, 102]
        assert s.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        s.close()


# ---------------------------------------------------------------- B -------
def test_b_successful_capture_does_not_commit_caller_transaction(env):
    """THE core test: inside a caller's open transaction the savepoint is
    nested — success leaves the outer transaction OPEN, the second
    connection sees NOTHING, and a caller rollback erases BOTH."""
    conn, second = env["conn"], env["second"]
    _foreign(conn)
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=42, messages=_two(env))
    # the album is written inside the outer transaction…
    assert conn.execute("SELECT COUNT(*) FROM post_items").fetchone()[0] == 2
    assert conn.execute("SELECT id FROM posts WHERE id=?",
                        (post.id,)).fetchone() is not None
    # …but the CALLER's transaction is still the caller's: untouched open,
    # invisible to any other connection, not committed by us.
    assert conn.in_transaction == 1
    assert _seen(second, "categories") == 0
    assert _seen(second, "posts") == 0
    # caller's rollback: BOTH operations disappear together
    conn.rollback()
    assert _seen(second, "categories") == 0
    assert _seen(second, "posts") == 0
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


# ---------------------------------------------------------------- C -------
def test_c_caller_commit_makes_both_durable(env):
    conn, second = env["conn"], env["second"]
    _foreign(conn)
    env["posts"].capture_album(source_id=1001, origin_chat=1001,
                               grouped_id=42, messages=_two(env))
    assert conn.in_transaction == 1          # still the caller's decision
    conn.commit()
    assert conn.in_transaction == 0
    s = second()
    try:
        assert s.execute(
            "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
        ).fetchone()[0] == 1
        assert s.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
        assert s.execute(
            "SELECT COUNT(*) FROM post_items").fetchone()[0] == 2
    finally:
        s.close()


# ---------------------------------------------------------------- D -------
def test_d_failed_capture_inside_caller_transaction(env):
    """Failure inside the caller's transaction: our changes vanish, the
    outer transaction stays open WITH the caller's work intact and
    uncommitted; the caller's own rollback then erases everything."""
    conn = env["conn"]
    flaky = FlakyConn(conn, fail_on="INSERT INTO post_items", hit=2)
    _foreign(conn)
    with pytest.raises(sqlite3.OperationalError):
        PostStore(flaky).capture_album(source_id=1001, origin_chat=1001,
                                       grouped_id=42, messages=_two(env))
    # our partial album is gone…
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM post_items").fetchone()[0] == 0
    # …the caller's transaction is still open and still holds its work…
    assert conn.in_transaction == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
    ).fetchone()[0] == 1
    # …invisible to the outside world (never committed)…
    assert _seen(env["second"], "categories") == 0
    assert _seen(env["second"], "posts") == 0
    # no global rollback happened (it would have destroyed the caller's txn)
    assert flaky.global_rollbacks == 0
    # the CALLER now rolls back: both operations disappear
    conn.rollback()
    assert conn.execute(
        "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
    ).fetchone()[0] == 0
    assert _seen(env["second"], "posts") == 0


# ---------------------------------------------------------------- E -------
def test_e_record_never_commits_a_caller_transaction(env):
    """Inside the caller's transaction the journal entry JOINS it: not
    independently durable, never committing the foreign work; a caller
    commit makes both durable; nothing is destroyed."""
    conn, second = env["conn"], env["second"]
    _foreign(conn)
    err_id = env["intake"].record(stage="capture", source_id=1001,
                                  tg_msg_id=9, exc=RuntimeError("x"))
    assert err_id > 0
    # the contract: NO unexpected global commit — the foreign transaction
    # is still open and still invisible outside:
    assert conn.in_transaction == 1
    assert _seen(second, "categories") == 0
    assert _seen(second, "intake_errors") == 0
    # the entry is durable exactly when the caller commits it:
    conn.commit()
    assert conn.in_transaction == 0
    s = second()
    try:
        assert s.execute(
            "SELECT COUNT(*) FROM intake_errors WHERE id=?",
            (err_id,)).fetchone()[0] == 1
        assert s.execute(
            "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
        ).fetchone()[0] == 1
    finally:
        s.close()
    # a caller ROLLBACK would discard the entry too — composition, not
    # independent durability (documented contract):
    _foreign(conn, "FOREIGN2", cid=6)
    err2 = env["intake"].record(stage="capture", source_id=1001, tg_msg_id=10,
                                exc=RuntimeError("y"))
    assert err2 > 0
    conn.rollback()
    assert conn.execute(
        "SELECT COUNT(*) FROM intake_errors WHERE id=?",
        (err2,)).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM categories WHERE name='FOREIGN2'"
    ).fetchone()[0] == 0


def test_e2_record_on_clean_connection_is_immediately_durable(env):
    """The production case: after the failed operation's savepoint was
    rolled back the connection is clean — the record's top-level RELEASE
    commits it, exactly the old commit() semantics."""
    conn, second = env["conn"], env["second"]
    err_id = env["intake"].record(stage="capture", source_id=1001,
                                  tg_msg_id=9, exc=RuntimeError("x"))
    assert err_id > 0
    assert conn.in_transaction == 0
    assert _seen(second, "intake_errors") == 1


# ---------------------------------------------------------------- F -------
def _prod_sequence(env, store_conn, intake_conn):
    """_flush_album's real path: capture fails -> except -> record()."""
    with pytest.raises(sqlite3.OperationalError):
        PostStore(store_conn).capture_album(
            source_id=1001, origin_chat=1001, grouped_id=42,
            messages=_two(env))
    return intake_conn.record(stage="capture", source_id=1001, tg_msg_id=101,
                              exc=RuntimeError("album capture failed"))


def test_f_production_sequence_clean_connection(env):
    conn, second = env["conn"], env["second"]
    flaky = FlakyConn(conn, fail_on="UPDATE posts SET file_names_l", hit=1)
    err_id = _prod_sequence(env, flaky, env["intake"])
    # journal durable (clean connection -> top-level RELEASE commits)…
    assert err_id > 0 and _seen(second, "intake_errors") == 1
    # …no partial album anywhere…
    assert _seen(second, "posts") == 0
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    # …and the connection is fully reusable afterwards.
    assert conn.in_transaction == 0
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=42, messages=_two(env))
    assert conn.execute("SELECT COUNT(*) FROM post_items").fetchone()[0] == 2


def test_f2_production_sequence_inside_caller_transaction(env):
    conn, second = env["conn"], env["second"]
    flaky = FlakyConn(conn, fail_on="UPDATE posts SET file_names_l", hit=1)
    _foreign(conn)
    err_id = _prod_sequence(env, flaky, IntakeErrorStore(conn))
    # the journal entry joined the caller's transaction (contract)…
    assert err_id > 0
    assert conn.in_transaction == 1
    # …no partial album, no foreign commit, no global rollback:
    assert _seen(second, "posts") == 0
    assert _seen(second, "intake_errors") == 0
    assert _seen(second, "categories") == 0
    assert flaky.global_rollbacks == 0
    conn.commit()
    assert _seen(second, "intake_errors") == 1
    assert _seen(second, "categories") == 1
    assert _seen(second, "posts") == 0


# ---------------------------------------------------------------- G -------
def test_g_file_names_failure_keeps_caller_transaction(env):
    conn = env["conn"]
    flaky = FlakyConn(conn, fail_on="UPDATE posts SET file_names_l", hit=1)
    _foreign(conn)
    with pytest.raises(sqlite3.OperationalError):
        PostStore(flaky).capture_album(source_id=1001, origin_chat=1001,
                                       grouped_id=42, messages=_two(env))
    assert conn.in_transaction == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
    ).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    assert flaky.global_rollbacks == 0
    assert flaky.global_commits == 0
    # the connection keeps working: the caller commits its own work, then a
    # fresh capture succeeds cleanly.
    conn.commit()
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=42, messages=_two(env))
    assert conn.execute("SELECT COUNT(*) FROM post_items WHERE post_id=?",
                        (post.id,)).fetchone()[0] == 2


# ---------------------------------------------------------------- H -------
class _FailMeta(PostStore):
    fail = False

    def _rebuild_meta_json(self, post_id, batch_msgs):
        if self.fail:
            raise sqlite3.OperationalError("disk on fire")
        super()._rebuild_meta_json(post_id, batch_msgs)


def test_h_meta_failure_both_modes(env):
    # mode 1: clean connection
    conn, second = env["conn"], env["second"]
    st = _FailMeta(conn)
    st.fail = True
    with pytest.raises(sqlite3.OperationalError):
        st.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                         messages=_two(env))
    assert conn.in_transaction == 0
    assert _seen(second, "posts") == 0
    # mode 2: inside the caller's transaction
    st2 = _FailMeta(conn)
    st2.fail = True
    _foreign(conn)
    with pytest.raises(sqlite3.OperationalError):
        st2.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                          messages=_two(env))
    assert conn.in_transaction == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
    ).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    conn.commit()
    assert _seen(second, "posts") == 0
    assert _seen(second, "categories") == 1


# ---------------------------------------------------------------- I -------
# Redesigned in the HARDENING pass: the old single test kept executing
# business operations on the SAME connection after a cleanup failure —
# contradicting the very "must not be reused" contract it asserted. Now
# the forbidden-reuse contract is proven on a dedicated connection with
# NO post-failure use (visibility checked through a second connection
# only), and normal cleanup is proven separately on another connection.

def _bare_env(tmp_path, name):
    path = os.path.join(str(tmp_path), name)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    Database(conn)
    return conn, path


def test_i1_bare_cleanup_failure_forbids_reuse(tmp_path):
    """Bare connection (no lifecycle): after a failed ROLLBACK TO the
    ORIGINAL exception propagates with diagnostics, no global rollback
    happens, and the test performs NO further SQL/commit/rollback/store
    operation on that connection — it declares its state unknown and is
    torn down safely. The caller's transaction is never claimed to have
    survived; data state is verified through an independent connection."""
    conn, path = _bare_env(tmp_path, "i1.sqlite3")
    conn.execute("INSERT INTO categories(id, name, topic_id, min_seconds) "
                 "VALUES (5, 'F', 1, 0)")
    assert conn.in_transaction == 1  # caller's transaction open

    class DoubleFlaky(FlakyConn):
        def execute(self, sql, *a, **kw):
            if sql.startswith("ROLLBACK TO"):
                raise sqlite3.OperationalError("injected cleanup failure")
            return super().execute(sql, *a, **kw)

    df = DoubleFlaky(conn, fail_on="UPDATE posts SET file_names_l", hit=1)
    with pytest.raises(sqlite3.OperationalError) as ei:
        PostStore(df).capture_album(source_id=1001, origin_chat=1001,
                                    grouped_id=42,
                                    messages=[_Msg(101), _Msg(102)])
    # original error preserved; cleanup error attached as diagnostics:
    cleanup_err = getattr(ei.value, "tgv_savepoint_cleanup_error", None)
    assert isinstance(cleanup_err, sqlite3.OperationalError)
    assert any("must not be reused" in n.lower()
               for n in ei.value.__notes__)
    assert df.global_rollbacks == 0  # no forbidden global-rollback fallback
    # the ONLY checks from here on run through an independent connection:
    c2 = sqlite3.connect(path)
    try:
        # the failed operation's changes are not visible; the caller's
        # uncommitted row is not visible either (nothing was committed).
        # We make NO claim about the caller transaction's final state —
        # it is unknown by contract.
        assert c2.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
        assert c2.execute(
            "SELECT COUNT(*) FROM categories WHERE name='F'").fetchone()[0] == 0
    finally:
        c2.close()
    # safe teardown: no functional use of the poisoned connection.
    conn.close()


def test_i2_normal_cleanup_keeps_caller_transaction(tmp_path):
    """Separate connection, separate scenario: main op fails, cleanup
    (ROLLBACK TO + RELEASE) succeeds — the ORIGINAL exception propagates
    unchanged, the connection is NOT declared unusable, the caller's
    transaction survives and stays open, and a following operation works
    with correct independent visibility."""
    conn, path = _bare_env(tmp_path, "i2.sqlite3")
    _foreign(conn)
    flaky = FlakyConn(conn, fail_on="UPDATE posts SET file_names_l", hit=1)
    with pytest.raises(sqlite3.OperationalError) as ei:
        PostStore(flaky).capture_album(source_id=1001, origin_chat=1001,
                                       grouped_id=42,
                                       messages=[_Msg(101), _Msg(102)])
    assert "injected" in str(ei.value)  # the injected main-op error itself
    assert not hasattr(ei.value, "tgv_savepoint_cleanup_error")
    assert flaky.global_rollbacks == 0 and flaky.global_commits == 0
    # caller's transaction survived the cleanup and stays open:
    assert conn.in_transaction == 1
    # the connection is usable — a following operation succeeds:
    post = PostStore(conn).capture_album(source_id=1001, origin_chat=1001,
                                         grouped_id=43,
                                         messages=[_Msg(401), _Msg(402)])
    assert conn.in_transaction == 1  # still nested: the caller decides
    conn.commit()
    c2 = sqlite3.connect(path)
    try:
        assert c2.execute("SELECT COUNT(*) FROM posts WHERE id=?",
                          (post.id,)).fetchone()[0] == 1
        assert c2.execute("SELECT COUNT(*) FROM post_items WHERE post_id=?",
                          (post.id,)).fetchone()[0] == 2
        assert c2.execute(
            "SELECT COUNT(*) FROM categories WHERE name='FOREIGN'"
        ).fetchone()[0] == 1
    finally:
        c2.close()
    conn.close()


# ---------------------------------------------------------------- J -------
def test_j_connection_recovery_after_handled_failure(env):
    conn, second = env["conn"], env["second"]
    flaky = FlakyConn(conn, fail_on="INSERT INTO post_items", hit=2)
    with pytest.raises(sqlite3.OperationalError):
        PostStore(flaky).capture_album(source_id=1001, origin_chat=1001,
                                       grouped_id=42, messages=_two(env))
    assert conn.in_transaction == 0
    # an unrelated commit persists NOTHING of the failed op:
    conn.commit()
    assert _seen(second, "posts") == 0
    # a correct following operation succeeds with exactly its own data:
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=42,
                                      messages=[_Msg(401), _Msg(402)])
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM post_items").fetchone()[0] == 2
    import json as _json
    meta = _json.loads(conn.execute(
        "SELECT meta_json FROM posts WHERE id=?", (post.id,)).fetchone()[0])
    assert [it["msg_id"] for it in meta["items"]] == [401, 402]
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert flaky.global_commits == 0  # no global commit by the store itself


# ---------------------------------------------------------------- K -------
def test_k_nested_savepoints(env):
    """A store operation inside the CALLER's own savepoint: the inner
    failure rolls back ONLY the inner savepoint, the outer context stays
    fully usable, and the caller decides the final outcome."""
    conn, second = env["conn"], env["second"]
    conn.execute("SAVEPOINT outer")
    conn.execute("INSERT INTO categories(id, name, topic_id, min_seconds) "
                 "VALUES (9, 'OUTER', 1, 0)")
    flaky = FlakyConn(conn, fail_on="INSERT INTO post_items", hit=2)
    with pytest.raises(sqlite3.OperationalError):
        PostStore(flaky).capture_album(source_id=1001, origin_chat=1001,
                                       grouped_id=42, messages=_two(env))
    # only the inner savepoint was discarded…
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    # …the outer context (and its row) is untouched and still open:
    assert conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 1
    # another operation works INSIDE the still-live outer savepoint:
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=43,
                                      messages=[_Msg(601), _Msg(602)])
    assert conn.execute("SELECT COUNT(*) FROM post_items").fetchone()[0] == 2
    # and only the CALLER's release makes anything visible:
    conn.execute("RELEASE outer")
    assert conn.in_transaction == 0
    s = second()
    try:
        assert s.execute("SELECT COUNT(*) FROM posts WHERE id=?",
                         (post.id,)).fetchone()[0] == 1
        assert s.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 1
    finally:
        s.close()


def test_k2_same_name_nesting_stacks_safely(env):
    """SQLite stacks same-named savepoints; RELEASE frees the most recent
    — the inner AtomicOp with the SAME name as an outer one must not free
    the outer scope."""
    conn = env["conn"]
    conn.execute("SAVEPOINT tgv_capture_album")   # caller uses the same name
    conn.execute("INSERT INTO categories(id, name, topic_id, min_seconds) "
                 "VALUES (7, 'SAME', 1, 0)")
    post = env["posts"].capture_album(source_id=1001, origin_chat=1001,
                                      grouped_id=42, messages=_two(env))
    # the caller's same-named savepoint is still open (not consumed by the
    # inner release — otherwise this RELEASE would fail "no such savepoint"):
    conn.execute("RELEASE SAVEPOINT tgv_capture_album")  # caller's outer one
    assert conn.in_transaction == 0
    assert conn.execute("SELECT COUNT(*) FROM post_items").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM categories "
                        "WHERE name='SAME'").fetchone()[0] == 1