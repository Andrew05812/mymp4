"""SQLite transaction ownership + connection invalidation helpers.

FINAL TRANSACTION OWNERSHIP PASS + FINAL SQLITE CONNECTION INVALIDATION
PASS.

The stores of this project share ONE per-thread connection wrapper
(``ThreadLocalConnection``). Thread-locality keeps connections apart, but
it says NOTHING about transaction ownership INSIDE one thread: several
stores may touch the same connection, and a plain ``conn.commit()`` from a
nested component would commit a transaction it never opened.

Ownership contract implemented by :class:`AtomicOp`:

- an operation wraps its writes in a SAVEPOINT and NEVER calls a global
  ``commit()`` or ``rollback()`` itself;
- a TOP-LEVEL ``RELEASE`` (no outer transaction was open when the operation
  started) commits the operation — for the normal clean-connection case
  this is exactly the old ``commit()`` semantics;
- inside a caller's already-open (outer) transaction the SAVEPOINT is a
  NESTED savepoint: ``RELEASE`` merges the operation's changes into it,
  the outer transaction stays open, and the CALLER alone decides whether
  to commit or roll it back. An operation never commits or discards a
  transaction it did not open.

Failure semantics (each row verified against a REAL sqlite3 connection,
tests I1-I7 in ``tests/test_connection_invalidation.py``):

============ ============ ============ =====================================
main op      ROLLBACK TO  RELEASE      behaviour
============ ============ ============ =====================================
success      —            success      normal completion
success      —            FAILURE      the operation CANNOT be confirmed:
                                        RuntimeError chained from the
                                        release error + connection
                                        invalidated (commit state unknown)
error        success      success      the ORIGINAL exception propagates
                                        unchanged; the connection stays
                                        usable (normal cleanup)
error        FAILURE      (skipped)    ORIGINAL exception propagates with
                                        structured diagnostics; RELEASE is
                                        NOT attempted — releasing after a
                                        failed rollback could COMMIT partial
                                        garbage — + connection invalidated
error        success      FAILURE      same as the row above
============ ============ ============ =====================================

When the connection runs under ``ThreadLocalConnection`` the invalidation
is REAL: the object is closed and permanently removed from the registry,
so the next lifecycle call gets a fresh connection and even stale raw
references fail loudly (``sqlite3.ProgrammingError``). When AtomicOp runs
on a bare connection with no lifecycle (possible in unit tests), it can
only attach diagnostics (``tgv_savepoint_cleanup_error`` attribute +
exception note) — the text then states the caller MUST NOT reuse the
connection; this limitation is documented, never papered over.
"""
from __future__ import annotations

import logging

_LOG = logging.getLogger("app.core.tx")


class AtomicOp:
    """``with AtomicOp(conn, name):`` — one atomic store operation.

    ``name`` is embedded verbatim in SAVEPOINT statements: callers must
    pass fixed literals (no user input — there is no injection surface).
    SQLite stacks same-named savepoints (RELEASE releases the most recent),
    so a fixed per-operation name is safe even for nested/re-entrant use.
    """

    __slots__ = ("conn", "name", "raw")

    def __init__(self, conn, name: str) -> None:
        self.conn = conn
        self.name = name
        # The registered connection this operation actually runs on (for
        # identity-checked invalidation). None on bare connections.
        getter = getattr(conn, "current_connection", None)
        self.raw = getter() if callable(getter) else None

    def __enter__(self) -> AtomicOp:
        self.conn.execute("SAVEPOINT " + self.name)
        return self

    # -- failure plumbing ---------------------------------------------------

    def _invalidate(self, what: str, cleanup_exc: Exception) -> None:
        """Log the failure and retire the connection when a lifecycle owns it.

        LOGGING CONTRACT (FINAL ATOMICOP LOGGING PASS): lifecycle log
        records carry PRE-FORMATTED strings only — never exception
        objects, tracebacks, or ``exc_info``. A handler that retains a
        ``LogRecord`` (pytest capture, in-memory handlers, Sentry-like
        breadcrumbs) would otherwise pin the traceback frames and every
        local of the failure path for as long as it keeps the record.
        """
        _LOG.error("AtomicOp %s: %s: %s", self.name, what,
                   repr(cleanup_exc))
        invalidate = getattr(self.conn, "invalidate_current", None)
        if callable(invalidate):
            try:
                invalidate(f"AtomicOp {self.name} cleanup failure: {what}; "
                           f"cause: {cleanup_exc!r}", expected=self.raw)
            except Exception as inv_exc:
                # The ORIGINAL failure is already logged above and the
                # caller's exception is untouched; this record must not
                # retain the invalidation failure object either.
                _LOG.error("[stage=invalidation] connection invalidation "
                           "itself failed: %s", repr(inv_exc))

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            # Success: RELEASE commits the operation iff THIS call opened
            # the transaction (top level). Inside a caller's open
            # transaction the nested release leaves that transaction open —
            # its commit belongs to the caller.
            try:
                self.conn.execute("RELEASE " + self.name)
            except Exception as release_exc:
                # A separate scenario (previous pass left it uncovered):
                # the body succeeded but the savepoint cannot be freed.
                # The commit state is UNKNOWN — we must not claim the
                # operation is durable, nor that a rollback happened; the
                # connection state is no longer trustworthy either.
                self._invalidate("RELEASE failed after a successful "
                                 "operation; commit state unknown",
                                 release_exc)
                raise RuntimeError(
                    f"savepoint '{self.name}' release failed after a "
                    "successful operation; the operation cannot be "
                    "confirmed and the connection has been invalidated") \
                    from release_exc
            return False

        # Operation failed: roll our writes back, release the savepoint.
        cleanup_exc: Exception | None = None
        try:
            self.conn.execute("ROLLBACK TO " + self.name)
        except Exception as e:
            cleanup_exc = e
        if cleanup_exc is None:
            try:
                self.conn.execute("RELEASE " + self.name)
            except Exception as e:
                cleanup_exc = e
        if cleanup_exc is None:
            # Normal cleanup: the ORIGINAL exception propagates unchanged
            # and the connection stays fully usable (test I6).
            return False

        # Cleanup failed. A global rollback here is FORBIDDEN — it would
        # destroy a caller-owned transaction we must not claim anything
        # about. Note that after a failed ROLLBACK TO the savepoint is
        # left open ON PURPOSE: attempting RELEASE could commit partial
        # garbage, so RELEASE is not tried. The ORIGINAL exception is
        # never replaced — it propagates with structured diagnostics, and
        # the connection is retired when a lifecycle owns it.
        self._invalidate(
            "savepoint cleanup failed after an operation error; the "
            "operation's changes cannot be safely undone",
            cleanup_exc)
        if exc is not None:
            try:
                exc.tgv_savepoint_cleanup_error = cleanup_exc
                exc.add_note(
                    f"tgv savepoint '{self.name}': cleanup failed "
                    f"({cleanup_exc!r}); "
                    + ("the connection has been INVALIDATED (retired from "
                       "its lifecycle and removed from the registry; a "
                       "physical-close failure, if any, is diagnosable via "
                       "the wrapper's close_failure_count) and must not be "
                       "reused" if callable(getattr(self.conn,
                                                     "invalidate_current",
                                                     None))
                       else "no lifecycle owns this connection — it MUST "
                            "NOT be reused"))
            except Exception as diag_exc:  # exotic exc types
                # No exc_info and no exception object: the ORIGINAL
                # operation error still propagates untouched; this is a
                # diagnostic record only (string form, see contract above).
                _LOG.debug("could not attach cleanup diagnostics to the "
                           "operation error: %s", repr(diag_exc))
        return False  # the original operation error propagates