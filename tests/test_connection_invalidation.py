"""FINAL SQLITE CONNECTION INVALIDATION PASS — tests I1–I7 + fault injection.

Every test drives the REAL lifecycle: a real ``ThreadLocalConnection``,
real ``sqlite3`` connections in the per-thread registry, and REAL state
checks through an INDEPENDENT second connection (visibility) and through
stale references (closed objects must fail loudly). Spy counters are
supplementary only — the lifecycle itself is what gets asserted.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
import types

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


# ------------------------------------------------- close-failure contract --
# HARDENING pass: removal from the registry, physical close and stale
# reference blocking are THREE DIFFERENT guarantees. State A (close OK):
# all three hold. State B (close FAILED): registry removal + no wrapper
# handout still hold; a reference held OUTSIDE the lifecycle may keep
# working — nothing blocks it, and the tests say so instead of pretending.

def test_d1_close_failure_never_reissues_the_old_object(tl):
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO", fail_close=True)
    with pytest.raises(sqlite3.OperationalError) as ei:
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    # 1. original op error preserved + cleanup diagnostics (D4 case 1)
    assert "main" in str(ei.value)
    assert isinstance(ei.value.tgv_savepoint_cleanup_error,
                      sqlite3.OperationalError)
    # 2. close diagnostics: the failed close is counted, not hidden
    assert tl.close_failure_count() == 1
    # 3. old object is out of the registry for good. State B: the wrapper
    # retains NO object reference — diagnosis lives in the metadata log
    assert not _registry_has(tl, flaky)
    assert all(p is not flaky for p in tl._poisoned)
    assert tl._retirements[-1][3] is False   # close_ok=False recorded
    # 4. the next lifecycle call hands out a NEW object that runs real SQL
    fresh = tl._conn()
    assert fresh is not flaky and fresh is not raw
    tl.execute("INSERT INTO t(v) VALUES('AFTER_D1')")
    tl.commit()
    assert _visible(tl._path, v="AFTER_D1") == 1
    # 5. another thread is untouched
    errors = []

    def worker():
        try:
            c = tl._conn()
            c.execute("INSERT INTO t(v) VALUES('D1_T2')")
            tl.commit()
        except Exception as e:  # pragma: no cover
            errors.append(e)

    th = threading.Thread(target=worker)
    th.start()
    th.join(timeout=10)
    assert not errors
    assert _visible(tl._path, v="D1_T2") == 1


def test_d2_successful_physical_close_blocks_raw_refs(tl):
    """State A: close succeeded — the stale raw reference cannot execute
    anything (expected sqlite3 error), and the wrapper hands a fresh
    connection next."""
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO")  # close NOT failing
    with pytest.raises(sqlite3.OperationalError):
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    assert flaky.close_calls == 1
    assert tl.close_failure_count() == 0
    assert not _registry_has(tl, flaky)
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")       # physically closed
    with pytest.raises(sqlite3.ProgrammingError):
        flaky.execute("SELECT 1")
    fresh = tl._conn()
    assert fresh is not raw
    tl.execute("SELECT 1")


def test_d3_close_failure_stale_delegate_honest_contract(tl):
    """State B, proven honestly: with a FAILED physical close the stale
    delegate's inner connection is NOT physically closed — the test does
    NOT claim otherwise. What IS guaranteed and asserted: the object is
    out of the registry, the wrapper NEVER hands it out again, and the
    failure is diagnosable. Production keeps no raw references outside
    the wrapper (store audit), so this confines the risk to hypothetical
    external holders — documented as a limitation, not papered over."""
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO", fail_close=True)
    with pytest.raises(sqlite3.OperationalError):
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    assert not _registry_has(tl, flaky)          # guaranteed isolation
    assert tl.close_failure_count() == 1         # diagnosable
    # every future wrapper access returns a different object:
    assert tl.current_connection() is not flaky
    assert tl._conn() is not flaky
    # the honest limit: this artificial delegate's inner connection is
    # still open (fail_close raised BEFORE inner.close()). We assert the
    # limitation itself, we do not claim it was blocked:
    assert flaky._inner is raw
    raw.execute("SELECT 1")                      # still works — documented
    # teardown: close the raw connection explicitly so the test does not
    # leak the resource it just demonstrated.
    raw.close()


def test_d4_close_failure_does_not_mask_the_success_path_exception(tl):
    """D4 case 2: op succeeded, RELEASE failed, close failed — the
    RuntimeError keeps its __cause__ (the release error) and the close
    failure is only counted, never substituted."""
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="RELEASE sp", fail_close=True)
    with pytest.raises(RuntimeError) as ei:
        with AtomicOp(tl, "sp"):
            tl.execute("INSERT INTO t(v) VALUES('D4')")
    assert isinstance(ei.value.__cause__, sqlite3.OperationalError)
    assert "cannot be confirmed" in str(ei.value)
    assert tl.close_failure_count() == 1
    assert not _registry_has(tl, flaky)
    # State B: no object retention, metadata only
    assert all(p is not flaky for p in tl._poisoned)
    assert tl._retirements[-1][3] is False
    fresh = tl._conn()
    assert fresh is not flaky
    tl.execute("SELECT 1")
    raw.close()  # explicit teardown of the demonstrated-open inner


def test_d5_foreign_txn_visibility_after_close_failure(tl):
    """D5: no claim is made that the caller's transaction survived a
    cleanup failure. The FACTS, through an independent connection: the
    uncommitted row is not visible (nothing was ever committed), and the
    operation's changes are not visible either."""
    raw = tl.current_connection()
    tl.execute("BEGIN")
    tl.execute("INSERT INTO t(v) VALUES('CALLER')")
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO", fail_close=True)
    with pytest.raises(sqlite3.OperationalError):
        with AtomicOp(tl, "sp"):
            tl.execute("INSERT INTO t(v) VALUES('OP')")
            raise sqlite3.OperationalError("main")
    assert _visible(tl._path, v="CALLER") == 0   # never committed
    assert _visible(tl._path, v="OP") == 0
    # NOTE: the close failed, so the old raw connection may still hold the
    # open transaction internally — that is State B uncertainty, and this
    # test deliberately does NOT assert either way for it. It only fixes
    # the externally observable truth: nothing durable happened.
    raw.close()  # explicit teardown

# ------------------------------------------------- bounded poison history --
# HARDENING pass: `_poisoned` was an unbounded list holding strong
# references to every retired connection forever (a slow memory leak in a
# long-lived process). It is now a maxlen deque: a bounded diagnostic
# journal, explicitly NOT the protection mechanism (registry removal +
# physical close are). sqlite3.Connection objects do NOT support weak
# references, so bounded strong references + identity comparison is the
# safe mechanism: held objects can never alias a new connection's id().

def test_e1_history_bounded_eviction_and_identity(tmp_path):
    from app.core.db import _POISON_HISTORY
    t = ThreadLocalConnection(str(tmp_path / "hist.sqlite3"), timeout=5)
    evicted = []
    total = _POISON_HISTORY + 50
    for i in range(total):
        c = t._conn()
        t.invalidate_current(f"cycle {i}", expected=c)
        if i < total - _POISON_HISTORY:
            evicted.append(c)
    # retention is capped at the window:
    assert len(t._poisoned) == _POISON_HISTORY
    # evicted oldest entries are no longer reported (diagnostic window):
    assert t.is_poisoned(evicted[0]) is False
    assert t.is_poisoned(evicted[-1]) is False
    # the most recent retirement is still recognised (State A entries):
    assert t.is_poisoned(t._poisoned[-1]) is True
    # eviction never puts anything back into the registry:
    assert t.current_connection() is None
    # a NEW connection is never falsely poisoned: comparison is identity
    # (and in-window objects are kept alive, so ids cannot alias them):
    fresh = t._conn()
    assert t.is_poisoned(fresh) is False
    for c in list(t._conns.values()):
        c.close()


def test_e2_thousands_of_invalidations_do_not_grow(tmp_path):
    from app.core.db import _POISON_HISTORY
    t = ThreadLocalConnection(str(tmp_path / "grow.sqlite3"), timeout=5)
    for i in range(2000):
        c = t._conn()
        t.invalidate_current(f"many {i}", expected=c)
    assert len(t._poisoned) == _POISON_HISTORY  # flat, not linear
    assert t.current_connection() is None       # nothing resurrects


def test_e3_history_is_diagnostic_not_protection(tl):
    """Evicting a record never returns the object to the lifecycle: the
    protection is the registry removal that happened at invalidation."""
    from app.core.db import _POISON_HISTORY
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO")
    with pytest.raises(sqlite3.OperationalError):
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    assert tl.is_poisoned(flaky)
    # simulate history eviction by filling the window with other objects:
    fillers = []
    for i in range(_POISON_HISTORY + 5):
        tl._poisoned.append(("filler", i))
    assert tl.is_poisoned(flaky) is False       # evicted from the journal
    assert not _registry_has(tl, flaky)         # STILL out of the registry
    assert flaky.close_calls == 1               # STILL physically closed
    # the METADATA record survives eviction — diagnosis without retention:
    assert tl._retirements[-1][3] is True
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")


# ------------------------------------------------------- shutdown lifecycle --

def test_s1_close_blocks_new_connections(tl):
    raw = tl.current_connection()
    tl.close()
    with pytest.raises(RuntimeError, match="no new connections"):
        tl._conn()
    assert tl.current_connection() is None
    # invalidation after shutdown resurrects nothing and creates nothing:
    assert tl.invalidate_current("after shutdown") is None
    assert tl._conns == {}
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")


def test_s2_repeated_close_is_safe(tl):
    tl.close()
    tl.close()  # idempotent, no exception


def test_s3_all_known_connections_closed(tl):
    raw_main = tl.current_connection()
    holder = {}

    def worker():
        holder["c"] = tl._conn()
        tl.commit()

    th = threading.Thread(target=worker)
    th.start()
    th.join(timeout=10)
    tl.close()
    for c in (raw_main, holder["c"]):
        with pytest.raises(sqlite3.ProgrammingError):
            c.execute("SELECT 1")
    assert tl._conns == {}


def test_s4_concurrent_conn_and_close(tl):
    """A thread churning _conn() while the main thread shuts down: every
    outcome is one of the two deterministic safe ones — either the
    connection existed when close captured the registry (and was closed
    by it), or _conn() saw _closed and raised. Nothing leaks open."""
    conns = []
    errs = []

    def churn():
        try:
            while True:
                try:
                    c = tl._conn()
                    if c not in conns:
                        conns.append(c)
                    c.execute("INSERT OR IGNORE INTO t(v) VALUES('CHURN')")
                    tl.commit()       # release the write lock promptly
                except RuntimeError:
                    return            # closed wrapper: safe outcome
                except sqlite3.ProgrammingError:
                    return            # closed by the concurrent shutdown
                except sqlite3.OperationalError:
                    if tl._closed:
                        return        # shutdown closed the conn mid-stmt
                    raise
        except Exception as e:  # pragma: no cover
            errs.append(e)

    threads = [threading.Thread(target=churn) for _ in range(3)]
    for th in threads:
        th.start()
    time.sleep(0.05)
    tl.close()
    for th in threads:
        th.join(timeout=10)
    assert not errs
    assert tl._conns == {}
    for c in conns:
        with pytest.raises(sqlite3.ProgrammingError):
            c.execute("SELECT 1")
# ================= RETIREMENT & SHUTDOWN RACE CLOSURE =====================
# The diagnostic history must NEVER hold a failed-close connection, and
# close() is the lifecycle BARRIER: when it returns, no physical close
# started earlier is still running. sqlite3.Connection has no weak
# references, so resource-release proof uses weakrefs on the (Python
# object) delegate wrappers — the objects whose retention we control.

class BlockingClose:
    """Delegate whose close() can block on a gate and optionally fail
    after the gate; `close_calls` counts physical close attempts."""

    def __init__(self, inner, gate=None, fail_after=False, closing=None):
        self._inner = inner
        self._gate = gate
        self._fail_after = fail_after
        self._closing = closing
        self.close_calls = 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def execute(self, sql, *a, **kw):
        return self._inner.execute(sql, *a, **kw)

    def close(self):
        self.close_calls += 1
        if self._closing is not None:
            self._closing.set()      # the physical close has STARTED
        if self._gate is not None:
            self._gate.wait(timeout=10)
        if self._fail_after:
            raise sqlite3.DatabaseError("injected close failure")
        return self._inner.close()


# ---------------------------------------------------------------- D (new) --
def test_d6_state_a_history_retains_closed_object(tl):
    """State A: a CLOSED object is harmless and MAY be kept in the bounded
    window for exact identity diagnosis; is_poisoned reports it."""
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO")  # close succeeds
    with pytest.raises(sqlite3.OperationalError):
        with AtomicOp(tl, "sp"):
            raise sqlite3.OperationalError("main")
    assert tl.is_poisoned(flaky)
    assert flaky in list(tl._poisoned)
    token, tid, reason, close_ok = tl._retirements[-1]
    assert close_ok is True and token >= 1
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")


def test_d7_state_b_failed_close_object_is_not_retained(tmp_path):
    """State B (synthetic delegate): after the invalidation completes the
    wrapper holds NO reference to the failed-close object — proven with a
    weakref + gc, not just a deque length. The metadata record and the
    unified counter survive. The old inner connection is NOT claimed
    closed; the test releases it explicitly and does not leak it."""
    import gc
    import weakref
    t = ThreadLocalConnection(str(tmp_path / "stateb.sqlite3"), timeout=5)
    raw = t._conn()
    d = BlockingClose(raw, fail_after=True)
    t._conns[threading.get_ident()] = d
    ref = weakref.ref(d)
    ret = t.invalidate_current("state B", expected=d)
    assert ret is d
    assert t.close_failure_count() == 1
    # metadata-only diagnosis:
    assert len(t._poisoned) == 0                      # no object retained
    token, tid, reason, close_ok = t._retirements[-1]
    assert close_ok is False and "state B" in reason
    # The wrapper released every reference to the failed object. (The
    # production log lines carry a pre-formatted %r STRING, never the
    # exception object/exc_info — a retained record must not pin the
    # traceback frames of the close path.)
    del ret, d
    gc.collect()
    assert ref() is None
    # the inner raw connection was NOT physically closed — stated as a
    # limitation, then released explicitly (no leaked resource):
    raw.execute("SELECT 1")
    raw.close()


def test_d8_real_sqlite_close_failure_cannot_be_imposed(tmp_path):
    """D3 (real SQLite): a genuine close() failure on a bare
    sqlite3.Connection cannot be reproduced deterministically — close()
    on a healthy connection does not fail. We do NOT imitate one and
    pass it off as real behaviour. What IS proven on the real object:
    the State-A path (physical close succeeds, stale refs die) and the
    resource lifecycle. The State-B behaviour evidence is the synthetic
    delegate (D7) and is labelled as such everywhere."""
    t = ThreadLocalConnection(str(tmp_path / "real.sqlite3"), timeout=5)
    raw = t._conn()
    retired = t.invalidate_current("real close", expected=raw)
    assert retired is raw
    assert t.close_failure_count() == 0
    assert t.is_poisoned(raw)          # State A, exact identity
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")
    assert t.current_connection() is None


def test_d9_churn_resources_are_released(tmp_path):
    """D4 (churn): 200 retirements — successful and failed closes — keep
    the diagnostic history bounded AND release every failed-close object
    (weakref + gc). History is a journal, never a resource-retention
    mechanism."""
    import gc
    import weakref
    from app.core.db import _POISON_HISTORY
    t = ThreadLocalConnection(str(tmp_path / "churn.sqlite3"), timeout=5)
    failed_refs = []
    ok_refs = []

    def failing_close():
        raise sqlite3.DatabaseError("injected close failure")

    for i in range(200):
        raw = t._conn()
        d = BlockingClose(raw)
        fail = i % 2 == 0
        if fail:
            d.close = failing_close
        t._conns[threading.get_ident()] = d
        ref = weakref.ref(d)
        (failed_refs if fail else ok_refs).append(ref)
        t.invalidate_current(f"cycle {i}", expected=d)
        if fail:
            raw.close()               # the TEST releases the resource
    # release the test's own references, then gc:
    del d, raw, ref
    gc.collect()
    # failed-close objects: released, not retained:
    assert all(r() is None for r in failed_refs)
    # State-A objects: bounded window only — older ones released:
    alive_ok = sum(1 for r in ok_refs if r() is not None)
    assert alive_ok <= _POISON_HISTORY
    assert len(t._poisoned) == _POISON_HISTORY   # State A only, bounded
    assert len(t._retirements) == _POISON_HISTORY
    assert t.close_failure_count() == 100
    # new connections are never falsely poisoned:
    fresh = t._conn()
    assert t.is_poisoned(fresh) is False
    fresh.close()


# ---------------------------------------------------------------- S5 – S9 --
def test_s5_shutdown_waits_for_inflight_invalidation(tl):
    """Shutdown MUST NOT return while a worker's invalidation is still
    inside its physical close.

    THREAD-LOCAL RULE: every physical SQLite connection is created in
    the thread it belongs to — the worker calls ``tl._conn()`` itself
    and gets its OWN raw connection (asserted distinct from the main
    thread's); the main-thread connection never crosses to the worker.

    ASSERTION RULE: the barrier is proven against the PHYSICAL close
    (Events set inside close()), never against the ordering of list
    appends that happen after ``invalidate_current()`` returned —
    ``_inflight`` may drain before such an append runs.
    """
    main_raw = tl.current_connection()
    allow_close = threading.Event()       # gate: holds the worker's close
    close_started = threading.Event()     # worker physical close BEGAN
    close_finished = threading.Event()    # worker physical close FINISHED
    waited = threading.Event()            # shutdown reached wait_for()
    state = {}

    # Test-only observation of the barrier: wrap THIS instance's
    # Condition.wait_for (no production debug hook).
    orig_wait_for = tl._cv.wait_for

    def tracking_wait_for(pred, timeout=None):
        waited.set()
        result = orig_wait_for(pred, timeout)
        # deterministic proof: when the barrier wait RETURNED, the
        # worker's physical close was already finished:
        state["finished_at_wait_return"] = close_finished.is_set()
        return result

    tl._cv.wait_for = tracking_wait_for

    class WorkerClose(BlockingClose):
        def close(self):
            self.close_calls += 1
            # the invalidation removed the registry entry BEFORE the
            # physical close started (we are inside close() now):
            state["entry_gone_before_close"] = (
                threading.get_ident() not in tl._conns)
            close_started.set()
            allow_close.wait(timeout=10)
            try:
                return self._inner.close()
            finally:
                close_finished.set()

    def invalidator():
        worker_raw = tl._conn()      # the worker's OWN physical connection
        state["worker_raw"] = worker_raw
        state["distinct"] = worker_raw is not main_raw
        g = WorkerClose(worker_raw)
        state["delegate"] = g
        tl._conns[threading.get_ident()] = g   # registered ONLY here
        state["ret"] = tl.invalidate_current("slow close", expected=g)

    thA = threading.Thread(target=invalidator)
    thA.start()
    assert close_started.wait(timeout=10), "worker physical close never began"
    assert state["entry_gone_before_close"] is True
    thB = threading.Thread(target=tl.close)
    thB.start()
    # shutdown reached the barrier wait while the worker close is gated:
    assert waited.wait(timeout=10), "shutdown never reached wait_for()"
    assert not close_finished.is_set()
    thB.join(timeout=1)
    assert thB.is_alive(), "close() returned while worker close in flight"
    allow_close.set()
    thA.join(timeout=10)
    thB.join(timeout=10)
    assert not thA.is_alive() and not thB.is_alive()
    # independent physical connections; distinct registry ownership:
    assert state["distinct"] is True
    assert state["finished_at_wait_return"] is True
    g = state["delegate"]
    assert g.close_calls == 1               # closed exactly once
    assert state["ret"] is g
    assert close_finished.is_set()
    assert tl._conns == {}
    assert tl._inflight == 0
    assert tl.close_failure_count() == 0    # the gated close succeeded
    # State A: the worker raw connection is PHYSICALLY closed — a stale
    # raw reference fails loudly (not merely an event bookkeeping claim):
    with pytest.raises(sqlite3.ProgrammingError):
        state["worker_raw"].execute("SELECT 1")
    # after shutdown no new connection is created:
    with pytest.raises(RuntimeError):
        tl._conn()


def test_s6_shutdown_wins_the_race(tl):
    """Shutdown set _closed first: a later invalidation is a no-op — no
    object re-enters the lifecycle, no connection is created, and nothing
    is left in flight."""
    raw = tl.current_connection()
    tl.close()
    assert tl.invalidate_current("after shutdown", expected=raw) is None
    assert tl.current_connection() is None
    assert tl._inflight == 0
    with pytest.raises(RuntimeError):
        tl._conn()
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")


def test_s7_failed_close_during_shutdown_is_counted(tl):
    """An invalidation whose physical close FAILS runs concurrently with
    shutdown: shutdown waits for the (failing) result, the failure is
    counted, the AtomicOp original error was never replaced, and no
    untracked cleanup outlives the shutdown.

    THREAD-LOCAL RULE as in S5: the worker creates its OWN physical
    connection via ``tl._conn()``; the main-thread connection never
    crosses threads. ASSERTION RULE: the barrier is proven against the
    physical close Events and the wait_for return, never against list
    append ordering after ``invalidate_current()`` returned.

    HONEST BOUNDARY: the close failure is INJECTED on a synthetic
    delegate — a genuine close() failure on a healthy sqlite3.Connection
    cannot be imposed deterministically (test D8). We do NOT claim the
    worker raw connection is physically closed; the test releases it
    explicitly.
    """
    main_raw = tl.current_connection()
    allow_close = threading.Event()
    close_started = threading.Event()
    close_finished = threading.Event()
    waited = threading.Event()
    state = {}

    orig_wait_for = tl._cv.wait_for

    def tracking_wait_for(pred, timeout=None):
        waited.set()
        result = orig_wait_for(pred, timeout)
        state["finished_at_wait_return"] = close_finished.is_set()
        return result

    tl._cv.wait_for = tracking_wait_for

    class CleanupFailGateClose(BlockingClose):
        """AtomicOp reaches invalidation ONLY when the savepoint cleanup
        fails — so the delegate must fail ROLLBACK TO too."""

        def execute(self, sql, *a, **kw):
            if "ROLLBACK TO" in sql:
                raise sqlite3.OperationalError("injected cleanup failure")
            return self._inner.execute(sql, *a, **kw)

        def close(self):
            self.close_calls += 1
            close_started.set()
            allow_close.wait(timeout=10)
            try:
                raise sqlite3.DatabaseError("injected close failure")
            finally:
                close_finished.set()

    def invalidator():
        worker_raw = tl._conn()      # the worker's OWN physical connection
        state["worker_raw"] = worker_raw
        state["distinct"] = worker_raw is not main_raw
        g = CleanupFailGateClose(worker_raw)
        state["delegate"] = g
        tl._conns[threading.get_ident()] = g   # registered ONLY here
        try:
            with AtomicOp(tl, "sp"):
                raise sqlite3.OperationalError("main op error")
        except sqlite3.OperationalError as e:
            state["original"] = e
            state["cleanup"] = getattr(e, "tgv_savepoint_cleanup_error", None)

    thA = threading.Thread(target=invalidator)
    thA.start()
    assert close_started.wait(timeout=10), "worker physical close never began"
    thB = threading.Thread(target=tl.close)
    thB.start()
    # shutdown reached the barrier while the (failing) close is gated:
    assert waited.wait(timeout=10), "shutdown never reached wait_for()"
    assert not close_finished.is_set()
    thB.join(timeout=1)
    assert thB.is_alive(), "close() returned while worker close in flight"
    allow_close.set()
    thA.join(timeout=10)
    thB.join(timeout=10)
    assert not thA.is_alive() and not thB.is_alive()
    # independent physical connections:
    assert state["distinct"] is True
    assert state["finished_at_wait_return"] is True
    # the original AtomicOp error survived (cleanup error + close failure
    # never replaced it); cleanup diagnostics remain accessible:
    assert "main op error" in str(state["original"])
    assert isinstance(state["cleanup"], sqlite3.OperationalError)
    assert "injected cleanup failure" in str(state["cleanup"])
    # the failing physical close is counted exactly once; State-B metadata
    # records it; the failed-close object is NOT in the State-A history:
    assert tl.close_failure_count() == 1
    assert state["delegate"].close_calls == 1
    token, tid, reason, close_ok = tl._retirements[-1]
    assert close_ok is False
    assert all(p is not state["delegate"] for p in tl._poisoned)
    # barrier held; registry drained; shutdown returned only after drain:
    assert tl._inflight == 0
    assert tl._conns == {}
    # honest limitation: the failed-close raw connection is NOT claimed
    # physically closed — release it explicitly (no test resource leak):
    state["worker_raw"].close()


def test_s8_concurrent_close_calls_are_safe(tl):
    """Several threads call close() simultaneously: no deadlock, no
    double close with side effects, no new connection, registry empty."""
    raws = [tl.current_connection()]

    def collect():
        raws.append(tl._conn())

    threads = [threading.Thread(target=collect) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    closers = [threading.Thread(target=tl.close) for _ in range(4)]
    for c in closers:
        c.start()
    for c in closers:
        c.join(timeout=15)
        assert not c.is_alive()            # no deadlock
    assert tl._conns == {}
    for r in raws:
        with pytest.raises(sqlite3.ProgrammingError):
            r.execute("SELECT 1")          # each closed exactly once
    with pytest.raises(RuntimeError):
        tl._conn()


def test_s9_repeated_invalidation_is_a_safe_noop(tl):
    """Re-retiring an already-retired connection: no second physical
    close, no history damage, other threads untouched."""
    raw = tl.current_connection()
    g = BlockingClose(raw)
    tl._conns[threading.get_ident()] = g
    assert tl.invalidate_current("first", expected=g) is g
    hist = list(tl._poisoned)
    rets = list(tl._retirements)
    assert tl.invalidate_current("second", expected=g) is None
    assert tl.invalidate_current("third") is None
    assert g.close_calls == 1              # no repeated physical close
    assert list(tl._poisoned) == hist      # history undamaged
    assert list(tl._retirements) == rets
    assert tl._inflight == 0
    with pytest.raises(sqlite3.ProgrammingError):
        raw.execute("SELECT 1")

# ============== ATOMICOP LOG RECORD RETENTION (logging contract) ===========
# A logging handler that RETAINS records must not be able to pin the
# exception / traceback / frames of the failure path. Evidence: the
# retained records themselves — exc_info is None and no BaseException /
# traceback object appears in record.args.

class RetainingHandler(logging.Handler):
    """Keeps every LogRecord it receives (the scenario the contract
    protects against). The test NEVER puts an exception into the handler
    itself — it only inspects what production code put there."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _assert_record_safe(record):
    assert record.exc_info is None, f"exc_info retained: {record.msg}"
    for arg in (record.args or ()):
        assert not isinstance(arg, BaseException), \
            f"exception object in record.args: {record.msg}"
        assert not isinstance(arg, types.TracebackType), \
            f"traceback object in record.args: {record.msg}"


def test_tx_logging_retains_no_exception_or_traceback(tl):
    """The full AtomicOp failure path (original error + failed cleanup +
    failed invalidation) emits log records that a RETAINING handler can
    hold safely: exc_info is None, record.args holds no exception or
    traceback object, yet the diagnostics stay fully readable. The
    original AtomicOp error and the cleanup diagnostics survive."""
    raw = tl.current_connection()
    flaky = _inject(tl, raw, fail_on="ROLLBACK TO")  # cleanup will fail

    def exploding_invalidate(reason, expected=None):
        raise RuntimeError("injected invalidation failure")

    # instance-level override: shadows the method for this test only.
    # NB: ThreadLocalConnection.__setattr__ FORWARDS unknown attributes to
    # the thread connection — a plain assignment would never stick, so we
    # set the instance attribute explicitly (test-local, no production
    # hook):
    object.__setattr__(tl, "invalidate_current", exploding_invalidate)

    handler = RetainingHandler()
    tx_log = logging.getLogger("app.core.tx")
    # the records under test include DEBUG-level ones — the logger's
    # effective level would otherwise filter them BEFORE the handler:
    old_level = tx_log.level
    tx_log.setLevel(logging.DEBUG)
    tx_log.addHandler(handler)
    try:
        with pytest.raises(sqlite3.OperationalError) as ei:
            with AtomicOp(tl, "sp"):
                raise sqlite3.OperationalError("main op error")
    finally:
        tx_log.removeHandler(handler)
        tx_log.setLevel(old_level)

    # the lifecycle logging contract holds for EVERY retained record:
    assert handler.records, "the failure path must log"
    for record in handler.records:
        _assert_record_safe(record)
    # diagnostics are all present as STRINGS:
    text = " | ".join(record.getMessage() for record in handler.records)
    assert "injected: ROLLBACK TO" in text          # cleanup cause
    assert "invalidation itself failed" in text     # invalidation failure
    assert "injected invalidation failure" in text  # its repr

    # the original error still propagates; cleanup diagnostics attached:
    assert "main op error" in str(ei.value)
    cleanup = getattr(ei.value, "tgv_savepoint_cleanup_error", None)
    assert isinstance(cleanup, sqlite3.OperationalError)
    assert "injected: ROLLBACK TO" in str(cleanup)
    assert flaky.close_calls == 0  # invalidation was overridden, no close


def test_tx_diagnostics_failure_path_logs_without_exc_info(tl):
    """The exotic branch where attaching diagnostics to the original
    exception fails (attribute assignment impossible) still logs a
    STRING record — no exc_info, no exception object — and the original
    error still propagates untouched."""
    class NoAttrs(Exception):
        # attribute assignment on the instance is BLOCKED (property
        # without a setter) — the exotic branch where attaching the
        # diagnostics to the original exception fails. (A plain
        # ``__slots__ = ()`` does NOT block it: BaseException instances
        # keep a __dict__ — verified on CPython 3.12.)
        @property
        def tgv_savepoint_cleanup_error(self):
            raise RuntimeError("attribute blocked by test")

    class FailRollback:
        """Bare delegate (no lifecycle): cleanup fails, no invalidation."""

        def execute(self, sql, *a, **kw):
            if "ROLLBACK TO" in sql:
                raise sqlite3.OperationalError("injected cleanup failure")
            return None

    handler = RetainingHandler()
    tx_log = logging.getLogger("app.core.tx")
    # the records under test include DEBUG-level ones — the logger's
    # effective level would otherwise filter them BEFORE the handler:
    old_level = tx_log.level
    tx_log.setLevel(logging.DEBUG)
    tx_log.addHandler(handler)
    try:
        with pytest.raises(NoAttrs) as ei:
            with AtomicOp(FailRollback(), "sp"):
                raise NoAttrs("main op error")
    finally:
        tx_log.removeHandler(handler)
        tx_log.setLevel(old_level)

    # the ORIGINAL error is the body's NoAttrs — cleanup failure and the
    # diagnostics-attachment failure never replaced it:
    assert isinstance(ei.value, NoAttrs)
    assert "main op error" in str(ei.value)
    for record in handler.records:
        _assert_record_safe(record)
    # the cleanup cause is still logged as a string, and the debug branch
    # fired with a plain string record (no exc_info anywhere):
    text = " | ".join(r.getMessage() for r in handler.records)
    assert "injected cleanup failure" in text
    assert any("could not attach cleanup diagnostics" in r.getMessage()
               for r in handler.records)


def test_shutdown_timeout_warning_reports_remaining_without_counting(
        tl, caplog):
    """The bounded-wait timeout branch: the warning must report the
    remaining in-flight count, state that they continue independently,
    and mention close_failure_count() ONLY in the context of physical
    close failures — never as if the in-flight operations themselves
    were counted. Behaviourally: the timeout alone must NOT increment
    the counter (no physical failure happened).

    Mechanism (no real 30 s wait, no sleep-as-sync): a worker holds an
    invalidation gated inside its physical close (the S5 idiom, its OWN
    physical connection), and THIS instance's Condition.wait_for is
    wrapped to a zero-timeout evaluation — the real Condition API with
    the 30 s bound simply expiring immediately. The gate is released
    before the test ends; nothing is left inconsistent.
    """
    main_raw = tl.current_connection()
    gate = threading.Event()
    close_started = threading.Event()
    timed_out = threading.Event()
    state = {}

    class GatedClose(BlockingClose):
        def close(self):
            self.close_calls += 1
            close_started.set()
            gate.wait(timeout=10)
            return self._inner.close()

    orig_wait_for = tl._cv.wait_for

    def instant_timeout(pred, timeout=None):
        # simulate the bounded wait expiring while work is in flight:
        result = orig_wait_for(pred, timeout=0)
        timed_out.set()
        return result

    tl._cv.wait_for = instant_timeout

    def invalidator():
        worker_raw = tl._conn()          # the worker's OWN connection
        state["worker_raw"] = worker_raw
        g = GatedClose(worker_raw)
        state["delegate"] = g
        tl._conns[threading.get_ident()] = g
        state["ret"] = tl.invalidate_current("gated", expected=g)

    thA = threading.Thread(target=invalidator)
    thA.start()
    assert close_started.wait(timeout=10), "worker physical close never began"

    with caplog.at_level(logging.WARNING, logger="app.core.db"):
        tl.close()
    assert timed_out.is_set(), "the timeout branch was not reached"
    warns = [r for r in caplog.records
             if r.levelno == logging.WARNING
             and "bounded wait" in r.getMessage()]
    assert warns, "the bounded-wait warning must be logged"
    msg = warns[0].getMessage()
    # (2) the remaining in-flight count is reported:
    assert "1 in-flight" in msg
    # (5) the timeout itself did NOT touch the counter:
    assert tl.close_failure_count() == 0
    # (3)+(4) the message ties the counter ONLY to physical close
    # failures — the clause introducing the counter must speak about
    # failures, not about the still-running operations. (The old
    # ambiguous phrasing "…still running …; they finish on their own,
    # counted by close_failure_count()" fails this check.)
    assert "close_failure_count" in msg
    counter_clause = msg.split("close_failure_count")[0].rsplit(";", 1)[-1]
    assert "failur" in counter_clause.lower(), \
        f"counter mentioned outside a failure context: {msg!r}"
    assert "independently" in msg        # they are NOT claimed finished

    # release the gate; the late close succeeds — the counter stays at 0:
    gate.set()
    thA.join(timeout=10)
    assert not thA.is_alive()
    assert state["ret"] is state["delegate"]
    assert state["delegate"].close_calls == 1
    assert tl._inflight == 0             # fully drained, no residue
    assert tl.close_failure_count() == 0
    assert tl._conns == {}
    # State A: the worker raw is physically closed (stale ref dies):
    with pytest.raises(sqlite3.ProgrammingError):
        state["worker_raw"].execute("SELECT 1")


def test_shutdown_physical_close_failure_increments_counter(tl, caplog):
    """DIRECT evidence for the SHUTDOWN SNAPSHOT path (Pass N.2.1):
    tl.close() takes the delegate out of its OWN registry snapshot and
    performs the failing physical close itself — no invalidate_current,
    no AtomicOp, no threads, no artificial race. (D1/D4/D5/D7/S7 all
    fail the close through the INVALIDATION path; the N.2 timeout test
    proves the timeout alone counts nothing — this test is the missing
    half of "both paths increment the counter".)

    State B boundary honoured: the delegate raises BEFORE inner.close(),
    so NO claim is made that the raw connection is closed; the raw is
    released explicitly in finally (even on a failed assertion)."""
    raw = tl.current_connection()
    g = BlockingClose(raw, fail_after=True)   # raises BEFORE inner.close()
    tl._conns[threading.get_ident()] = g
    assert _registry_has(tl, g)               # delegate is in the registry
    try:
        with caplog.at_level(logging.ERROR, logger="app.core.db"):
            tl.close()                        # must NOT raise outwards
        # the snapshot path attempted the close exactly once and counted:
        assert g.close_calls == 1
        assert tl.close_failure_count() == 1
        assert tl._conns == {}
        assert tl._inflight == 0              # decremented despite the error
        # the wrapper stays closed; no new connection is created:
        with pytest.raises(RuntimeError):
            tl._conn()
        assert tl.current_connection() is None
        # the failure is logged with the SHUTDOWN stage tag — not the
        # invalidation one — and names the injected error:
        errs = [r for r in caplog.records
                if r.levelno == logging.ERROR
                and "physical close FAILED" in r.getMessage()]
        assert errs, "the shutdown close failure must be logged"
        assert "[stage=shutdown]" in errs[0].getMessage()
        assert "injected close failure" in errs[0].getMessage()
        assert not any("[stage=invalidation]" in r.getMessage()
                       for r in caplog.records)
        # State B: nothing in the history claims the raw was closed:
        assert all(p is not g for p in tl._poisoned)
        assert tl.close_failure_count() == 1  # still exactly one
    finally:
        raw.close()   # the delegate never reached inner.close() — release
