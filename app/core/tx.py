"""SQLite transaction ownership helpers (FINAL TRANSACTION OWNERSHIP PASS).

The stores of this project share ONE per-thread connection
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

If the savepoint machinery itself fails (ROLLBACK TO / RELEASE raises), a
global ``rollback()`` is FORBIDDEN as a fallback — it would destroy a
caller-owned transaction. Both the original operation error and the
cleanup error surface (chained), and the connection must be treated as
unusable afterwards; it is never silently returned to normal use.
"""
from __future__ import annotations


class AtomicOp:
    """``with AtomicOp(conn, name):`` — one atomic store operation.

    ``name`` is embedded verbatim in SAVEPOINT statements: callers must
    pass fixed literals (no user input — there is no injection surface).
    SQLite stacks same-named savepoints (RELEASE releases the most recent),
    so a fixed per-operation name is safe even for nested/re-entrant use.
    """

    __slots__ = ("conn", "name")

    def __init__(self, conn, name: str) -> None:
        self.conn = conn
        self.name = name

    def __enter__(self) -> AtomicOp:
        self.conn.execute("SAVEPOINT " + self.name)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            # Success: RELEASE commits the operation iff THIS call opened
            # the transaction (top level). Inside a caller's open
            # transaction the nested release leaves that transaction open —
            # its commit belongs to the caller.
            self.conn.execute("RELEASE " + self.name)
            return False
        try:
            self.conn.execute("ROLLBACK TO " + self.name)
            self.conn.execute("RELEASE " + self.name)
        except Exception as cleanup_exc:
            # The savepoint machinery failed: our writes cannot be safely
            # undone. A global rollback here is FORBIDDEN — it would destroy
            # a caller-owned transaction. Surface BOTH errors, chained; the
            # connection is no longer trustworthy and must not be reused.
            raise RuntimeError(
                f"savepoint '{self.name}' cleanup failed after an operation "
                "error; the connection must not be reused") from cleanup_exc
        return False  # the original operation error propagates