"""FINAL SQLITE CONNECTION INVALIDATION PASS — tests I1–I7 + fault injection.

Every test drives the REAL lifecycle: a real ``ThreadLocalConnection``,
real ``sqlite3`` connections in the per-thread registry, and REAL state
checks through an INDEPENDENT second connection (visibility) and through
stale references (closed objects must fail loudly). Spy counters are
supplementary only — the lifecycle itself is what gets asserted.
"""
from __future__ import annotations

import sqlite3
import threading

import pytest

from app.core.db import Database, ThreadLocalConnection
from app.core.posts import PostStore
from app.core.tx import AtomicOp


class FlakyConn:
    """Delegates to the REAL registered connection; injects exceptions on
    exact statement fragments. Counters are secondary; the real lifecycle
    (registry, close semantics, second-connection visibility) is primary."""

    def __init__(self, inner, fail_on=None, exc=None, fail_close=False):
        self._inner = inner
        # a statement fragment, or a tuple of them
        self._fail_on = (fail_on,) if isinstance(fail_on, str) else fail_on
        self._exc = exc or sqlite3.OperationalError
        self._fail_close = fail_close
        self.close_calls = 0
        self.global_rollbacks = 0
        self.global_commits = 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def execute(self, sql, *a, **kw):
        if self._fail_on and any(f in sql for f in self._fail_on):
            hit = next(f for f in self._fail_on if f in sql)
            raise self._exc("injected: " + hit[:40])
        return self._inner.execute(sql, *a, **kw)

    def rollback(self):
        self.global_rollbacks += 1
        return self._inner.rollback()

    def commit(self):
        self.global_commits += 1
        return self._inner.commit()

    def close(self):
        self.close_calls += 1
        if self._fail_close:
            raise sqlite3.DatabaseError("injected close failure")
        return self._inner.close()


class _Msg:
    def __init__(self, i: int):
        self.id = i
        self.text = None
        self.date = 1.0
        self.chat_id = 1001
        self.media = f"m{i}"
        self.gif = False
        self.video = None
        self.video_note = None
        self.animation = None
        self.photo = None
        self.document = None
        self.grouped_id = None


@pytest.fixture()
def tl(tmp_path):
    t = ThreadLocalConnection(str(tmp_path / "inval.sqlite3"), timeout=5)
    raw = t._conn()
    raw.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT UNIQUE)")
    t.commit()
    Database(t)  # full store schema (posts/post_items/…) via the wrapper
    yield t
    for c in list(t._conns.values()):
        try:
            c.close()
        except Exception:
            pass


def _inject(t, raw, **kw):
    """Put a fault-injecting delegate into the registry IN PLACE of the
    real connection (the real lifecycle object; nothing else changes)."""
    f = FlakyConn(raw, **kw)
    t._conns[threading.get_ident()] = f
    return f


def _registry_has(t, obj):
    return t._conns.get(threading.get_ident()) is obj


def _second(path):
    return sqlite3.connect(path)


def _visible(path, table="t", v=None):
    c = _second(path)
    try:
        if v is None:
            return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        return c.execute(f"SELECT COUNT(*) FROM {table} WHERE v=?",
                         (v,)).fetchone()[0]
    finally:
        c.close()


# ---------------------------------------------------------------- I1 -------
def test_i1_rollback_to_failure_invalidates_connection(tl):
    path = tl._path
    raw = tl.current_connection()
    tl.execute("BEGIN")
    tl.execute("INSERT INTO t(v) VALUES('CALLER')")
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO")
    with pytest.raises(sqlite3.OperationalError) as ei:
        with AtomicOp(tl, "sp"):
            tl.execute("INSERT INTO t(v) VALUES('OP')")
            raise sqlite3.OperationalError("main op failed")
    # ORIGINAL exception, never replaced; cleanup error in diagnostics:
    assert "main op failed" in str(ei.value)
    assert isinstance(ei.value.tgv_savepoint_cleanup_error,
                      sqlite3.OperationalError)
    assert any("INVALIDATED" in n for n in ei.value.__notes__)
    # REAL invalidation: out of the registry, recorded, closed exactly once
    assert not _registry_has(tl, flaky)
    assert tl.is_poisoned(flaky)
    assert flaky.close_calls == 1
    assert flaky.global_rollbacks == 0  # no forbidden global-rollback fallback
    # the next lifecycle request creates a NEW connection (new identity):
    fresh = tl._conn()
    assert fresh is not flaky and fresh is not raw
    assert tl.current_connection() is fresh
    # the stale raw reference cannot keep working silently:
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        flaky.execute("SELECT 1")
    # HONEST state: the close discarded the caller's open transaction —
    # we never claim it survived; the independent connection sees NOTHING:
    assert _visible(path, v="CALLER") == 0
    assert _visible(path, v="OP") == 0
    # and the new connection is fully usable:
    tl.execute("INSERT INTO t(v) VALUES('AFTER')")
    tl.commit()
    assert _visible(path, v="AFTER") == 1


# ---------------------------------------------------------------- I2 -------
def test_i2_release_during_cleanup_invalidates_connection(tl):
    path = tl._path
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="RELEASE sp")
    with pytest.raises(sqlite3.OperationalError) as ei:
        with AtomicOp(tl, "sp"):
            tl.execute("INSERT INTO t(v) VALUES('OP')")
            raise sqlite3.OperationalError("main op failed")
    assert "main op failed" in str(ei.value)  # original preserved
    assert isinstance(ei.value.tgv_savepoint_cleanup_error,
                      sqlite3.OperationalError)
    assert not _registry_has(tl, flaky)
    assert tl.is_poisoned(flaky) and flaky.close_calls == 1
    fresh = tl._conn()
    assert fresh is not raw
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")
    assert _visible(path, v="OP") == 0  # discarded, never claimed durable
    tl.execute("SELECT 1")               # new connection works


# ---------------------------------------------------------------- I3 -------
def test_i3_release_failure_on_success_path_invalidates(tl):
    """Body succeeded, RELEASE failed: the operation CANNOT be confirmed —
    no false durability claim, no false rollback claim, invalidation,
    fresh connection next, independent visibility proves the truth."""
    path = tl._path
    tl.execute("INSERT INTO t(v) VALUES('BASE')")
    tl.commit()
    assert _visible(path, v="BASE") == 1
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="RELEASE sp")
    with pytest.raises(RuntimeError) as ei:
        with AtomicOp(tl, "sp"):
            tl.execute("INSERT INTO t(v) VALUES('UNCOMMITTED')")
    # chained from the real release error; message admits the uncertainty:
    assert isinstance(ei.value.__cause__, sqlite3.OperationalError)
    assert "cannot be confirmed" in str(ei.value)
    # invalidation actually happened:
    assert not _registry_has(tl, flaky)
    assert tl.is_poisoned(flaky) and flaky.close_calls == 1
    # visibility truth on an independent connection: BASE durable, the
    # unconfirmed operation discarded (close rolled its transaction back):
    assert _visible(path, v="BASE") == 1
    assert _visible(path, v="UNCOMMITTED") == 0
    # next request gets a fresh connection:
    fresh = tl._conn()
    assert fresh is not raw
    tl.execute("INSERT INTO t(v) VALUES('AFTER')")
    tl.commit()
    assert _visible(path, v="AFTER") == 1


# ---------------------------------------------------------------- I4 -------
def test_i4_stale_references_cannot_continue(tl):
    """A store holding the WRAPPER keeps working on a fresh connection;
    a stale reference to the old connection object fails loudly. The
    honest protection level is stated: closed-object guard covers raw
    references because the connection was actually closed."""
    path = tl._path
    raw = tl.current_connection()
    store = PostStore(tl)                      # store keeps the wrapper
    # main op fails AND the rollback cleanup fails on the same connection:
    flaky = _inject(tl, raw,
                    fail_on=("UPDATE posts SET file_names_l", "ROLLBACK TO"))
    msgs = [_Msg(101), _Msg(102)]
    with pytest.raises(sqlite3.OperationalError):
        store.capture_album(source_id=1001, origin_chat=1001, grouped_id=42,
                            messages=msgs)
    assert tl.is_poisoned(flaky) and flaky.close_calls == 1
    # stale raw references are dead:
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT COUNT(*) FROM posts")
    # the SAME store instance now works — through the wrapper the registry
    # hands it a NEW connection; nothing resurrects the poisoned object:
    post = store.capture_album(source_id=1001, origin_chat=1001,
                               grouped_id=42, messages=msgs)
    assert post.id is not None
    tl.commit()  # top-level flush of the clean-connection op? (RELEASE did it)
    c = _second(path)
    try:
        assert c.execute("SELECT COUNT(*) FROM post_items").fetchone()[0] == 2
    finally:
        c.close()
    # no other lifecycle path returns the old object either. The poisoned
    # identity is the registry object the operation ran on (the delegate);
    # the real connection under it is closed through it (ProgrammingError
    # asserted above) and the fresh one is clean:
    fresh = tl.current_connection()
    assert fresh is not raw and not tl.is_poisoned(fresh)


# ---------------------------------------------------------------- I5 -------
def test_i5_two_threads_are_isolated(tl):
    path = tl._path
    raw_main = tl.current_connection()
    ready = threading.Event()
    go = threading.Event()
    results = {}

    def worker():
        c = tl._conn()                      # this thread's OWN connection
        c.execute("INSERT INTO t(v) VALUES('T2')")
        tl.commit()
        results["conn"] = c
        ready.set()
        go.wait(timeout=10)                 # let the main thread poison first
        results["still_same"] = tl.current_connection() is c
        results["not_poisoned"] = not tl.is_poisoned(c)
        c.execute("INSERT INTO t(v) VALUES('T2B')")
        tl.commit()                         # still fully working

    th = threading.Thread(target=worker)
    th.start()
    assert ready.wait(timeout=10)
    # poison the MAIN thread's connection through its cleanup path
    flaky = _inject(tl, raw_main, fail_on="ROLLBACK TO")
    with pytest.raises(sqlite3.OperationalError):
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main failed")
    assert tl.is_poisoned(flaky)
    go.set()
    th.join(timeout=10)
    assert results["still_same"] is True    # worker kept its connection
    assert results["not_poisoned"] is True  # main's invalidation stayed local
    # the main thread's NEXT request gets a fresh connection, distinct from
    # the worker's — the two objects never crossed:
    fresh = tl._conn()
    assert fresh is not raw_main and fresh is not results["conn"]
    assert not tl.is_poisoned(fresh)
    c2 = _second(path)
    try:
        assert c2.execute(
            "SELECT COUNT(*) FROM t WHERE v IN ('T2','T2B')").fetchone()[0] == 2
    finally:
        c2.close()


# ---------------------------------------------------------------- I6 -------
def test_i6_normal_cleanup_does_not_invalidate(tl):
    path = tl._path
    raw = tl.current_connection()
    tl.execute("BEGIN")
    tl.execute("INSERT INTO t(v) VALUES('CALLER')")
    flaky = _inject(tl, raw, fail_on="MAIN_BOOM")  # cleanup statements NOT failing
    with pytest.raises(sqlite3.OperationalError) as ei:
        with AtomicOp(tl, "sp"):
            tl.execute("INSERT INTO t(v) VALUES('OP')")
            raise sqlite3.OperationalError("boom")
    # original semantics preserved: plain original error, NO diagnostics
    assert "boom" in str(ei.value)
    assert not hasattr(ei.value, "tgv_savepoint_cleanup_error")
    # connection NOT invalidated: still registered, not poisoned, not closed
    assert _registry_has(tl, flaky)
    assert tl.is_poisoned(flaky) is False
    assert flaky.close_calls == 0
    assert flaky.global_rollbacks == 0
    # caller's transaction survived and stays open (AtomicOp semantics):
    assert raw.in_transaction == 1
    assert _visible(path, v="CALLER") == 0  # still uncommitted
    raw.commit()
    assert _visible(path, v="CALLER") == 1
    # further work proceeds normally:
    with AtomicOp(tl, "sp2"):
        tl.execute("INSERT INTO t(v) VALUES('NEXT')")
    tl.commit()
    assert _visible(path, v="NEXT") == 1


# ---------------------------------------------------------------- I7 -------
def test_i7_repeated_invalidation_is_safe(tl):
    raw = tl.current_connection()
    c = tl.invalidate_current("first", expected=raw)
    assert c is raw and tl.is_poisoned(raw)
    # repeat: no crash, no-op, does not re-register, does not touch new:
    assert tl.invalidate_current("second") is None
    fresh = tl._conn()
    assert tl.invalidate_current("wrong-expected", expected=object()) is None
    assert tl.current_connection() is fresh  # mismatched expected: untouched
    assert tl.is_poisoned(fresh) is False
    tl.execute("INSERT INTO t(v) VALUES('OK')")
    tl.commit()
    assert _visible(path_of(tl), v="OK") == 1


def path_of(t):  # small helper to keep the line above readable
    return t._path


# ------------------------------------------------- fault injection classes --
@pytest.mark.parametrize("exc", [
    sqlite3.OperationalError,
    sqlite3.InterfaceError,
    RuntimeError,  # synthetic non-sqlite exception from the wrapper layer
])
@pytest.mark.parametrize("stage", ["ROLLBACK TO", "RELEASE sp"])
def test_f_injection_exception_classes(tl, exc, stage):
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on=stage, exc=exc)
    with pytest.raises(sqlite3.OperationalError) as ei:  # main op error type
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    # invalidation regardless of the cleanup exception class
    assert tl.is_poisoned(flaky)
    assert flaky.close_calls == 1
    assert not _registry_has(tl, flaky)
    diag = getattr(ei.value, "tgv_savepoint_cleanup_error", None)
    assert isinstance(diag, exc)
    fresh = tl._conn()
    assert fresh is not raw
    tl.execute("SELECT 1")


def test_f_close_failure_does_not_mask_original(tl):
    """The connection close itself fails: the ORIGINAL operation error
    still propagates, the connection is out of the registry (isolation),
    and the next request still gets a fresh connection."""
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO", fail_close=True)
    with pytest.raises(sqlite3.OperationalError) as ei:
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    assert "main" in str(ei.value)
    assert isinstance(ei.value.tgv_savepoint_cleanup_error,
                      sqlite3.OperationalError)
    assert flaky.close_calls == 1
    assert not _registry_has(tl, flaky)  # out even though close failed
    fresh = tl._conn()
    assert fresh is not flaky
    tl.execute("SELECT 1")
    # the close-failed object is recorded as poisoned anyway (isolated):
    assert tl.is_poisoned(flaky)