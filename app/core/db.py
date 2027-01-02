"""SQLite persistence for tg-video (runtime DB stays on the mini PC only).

Versioned, transactional, idempotent migrations preserve v1 data
(channels -> sources) and the dedup table.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import deque

from app.core import schema_v5
from app.core import topics as _topics

# Sentinel: "field not provided" for update_topic (distinct from None = set to NULL).
_UNSET = object()


# Upper bound of the poison diagnostic history (app/core/db.py, HARDENING
# pass). `sqlite3.Connection` objects do NOT support weak references
# (CPython: "cannot create weak reference to 'sqlite3.Connection' object"),
# so the history holds STRONG references inside a maxlen deque: retention
# is bounded at this many (already closed) connection objects regardless
# of process lifetime, and identity comparisons stay exact because a held
# object can never have its id() reused.
_POISON_HISTORY = 64


class ThreadLocalConnection:
    """Route every sqlite operation to the CALLING thread's own connection.

    A single sqlite3 connection must not be shared across threads: even with
    ``check_same_thread=False`` it is not safe, and concurrent use corrupts
    cursors and lets one thread's implicit transaction leak into another's
    commit. Under real API + worker load this surfaces as 500s (``fetchone()
    -> None`` on a ``COUNT(*)`` and ``InterfaceError: bad parameter or other
    API misuse``).

    The recommended model is used here instead: **one connection per thread**
    to the same on-disk WAL database. Each thread's connection (and its cursors
    and its implicit transaction) is touched only by that thread, so nothing is
    ever shared across threads. Concurrency between connections is left to
    SQLite's own file locking (``busy_timeout`` = the connect ``timeout``).
    ``journal_mode=WAL`` is a per-file property (inherited by every connection
    to the file); ``foreign_keys`` is per-connection, so it is re-set on each.

    Drop-in at the call sites: stores call ``self.conn.execute(...).fetchone()``
    etc., all of which resolve to the current thread's real connection + real
    cursors. A per-connection commit flushes that thread's writes to the file.
    """

    _INTERNAL = ("_path", "_timeout", "_row_factory", "_lock", "_conns", "_closed",
                 "_poisoned", "_close_failures", "_cv", "_inflight",
                 "_retirements", "_retire_seq")

    def __init__(self, path, *, timeout: float = 30.0,
                 row_factory=sqlite3.Row) -> None:
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_timeout", timeout)
        object.__setattr__(self, "_row_factory", row_factory)
        object.__setattr__(self, "_lock", threading.Lock())
        object.__setattr__(self, "_conns", {})
        object.__setattr__(self, "_closed", False)
        object.__setattr__(self, "_poisoned", deque(maxlen=_POISON_HISTORY))
        object.__setattr__(self, "_close_failures", 0)
        # Lifecycle synchronisation (RETIREMENT & SHUTDOWN RACE CLOSURE):
        # every physical close in flight — from invalidation or from
        # shutdown — is counted in `_inflight` under the same lock; close()
        # is the lifecycle barrier and WAITS for the counter to drain, so
        # when close() returns no physical close started earlier is left
        # running behind it.
        object.__setattr__(self, "_cv", threading.Condition(self._lock))
        object.__setattr__(self, "_inflight", 0)
        # Bounded METADATA-ONLY retirement history (no object references):
        # (token, thread_id, reason, close_ok). Tokens are monotonic; ids of
        # retired objects are NEVER stored, so a reused Python id can never
        # produce a false diagnosis.
        object.__setattr__(self, "_retirements", deque(maxlen=_POISON_HISTORY))
        object.__setattr__(self, "_retire_seq", 0)

    def _conn(self) -> sqlite3.Connection:
        tid = threading.get_ident()
        with self._lock:
            if self._closed:
                # SHUTDOWN CONTRACT: a closed wrapper never silently
                # creates new connections again (the process is shutting
                # down; creating fresh handles here would leak them).
                raise RuntimeError(
                    "ThreadLocalConnection is closed; no new connections "
                    "are created after shutdown")
            c = self._conns.get(tid)
            if c is None:
                c = sqlite3.connect(self._path, timeout=self._timeout,
                                    check_same_thread=False)
                c.row_factory = self._row_factory
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA foreign_keys=ON")
                self._conns[tid] = c
            return c

    def __getattr__(self, name: str):
        # Called only when normal lookup misses -> route to this thread's conn.
        return getattr(self._conn(), name)

    def __setattr__(self, name: str, value) -> None:
        if name in self._INTERNAL:
            object.__setattr__(self, name, value)
            return
        # e.g. ``conn.row_factory = sqlite3.Row`` -> apply to this thread's
        # connection (consistent with the per-connection init above).
        setattr(self._conn(), name, value)

    def close(self) -> None:
        """Idempotent shutdown — and the LIFECYCLE BARRIER.

        Contract (RETIREMENT & SHUTDOWN RACE CLOSURE):

        * marks the wrapper closed and empties the registry under the
          lock; ``_conn()`` raises from then on (no new connections);
        * takes responsibility for every registered connection by counting
          its physical close as an in-flight operation BEFORE releasing
          the lock — a concurrent :meth:`invalidate_current` can no longer
          pick up those connections (the registry is already empty);
        * WAITS for ``_inflight`` to drain: every invalidation started
          before or during the shutdown has finished its physical close
          (success or counted failure) before this method returns. When
          close() returns, no physical close started earlier is still
          running behind it;
        * physical closes run OUTSIDE the lock (a close may block; the
          lock is never held across it) and every failure is counted in
          the unified :meth:`close_failure_count` and logged with its
          stage — shutdown never claims "all connections closed" when a
          failure occurred, and never raises (it must not replace a
          caller's exception when shutdown is an error path);
        * a drain that cannot finish within the bounded wait is logged
          honestly instead of hanging shutdown forever; physical close
          failures remain visible via the counter and logs;
        * repeated concurrent close() calls are safe: each drains the same
          counter; the registry snapshot makes double-closing impossible
          (only the caller that captured an entry closes it).
        """
        with self._cv:
            self._closed = True
            snapshot = list(self._conns.values())
            self._conns.clear()
            self._inflight += len(snapshot)   # shutdown owns these closes
        log = logging.getLogger("app.core.db")
        for c in snapshot:
            try:
                c.close()
            except Exception as exc:
                with self._cv:
                    self._close_failures += 1
                # NB: pre-formatted %r string — see the invalidation path.
                log.error("[stage=shutdown] physical close FAILED during "
                          "shutdown: %r; the object is out of the registry "
                          "but cannot be claimed closed", repr(exc))
            finally:
                with self._cv:
                    self._inflight -= 1
                    self._cv.notify_all()
        with self._cv:
            self._cv.wait_for(lambda: self._inflight == 0, timeout=30)
            if self._inflight:
                # NB: the counter tracks FAILED PHYSICAL closes only — a
                # remaining in-flight close may finish successfully and
                # never touch it; the timeout itself is never counted.
                log.warning("shutdown: %s in-flight close(s) still running "
                            "after the bounded wait; they continue "
                            "independently; any physical close failures "
                            "are counted by close_failure_count()",
                            self._inflight)

    # -- connection invalidation (FINAL SQLITE CONNECTION INVALIDATION PASS) --

    def current_connection(self) -> sqlite3.Connection | None:
        """This thread's registered connection WITHOUT creating one."""
        with self._lock:
            return self._conns.get(threading.get_ident())

    def invalidate_current(self, reason: str,
                           expected: sqlite3.Connection | None = None,
                           ) -> sqlite3.Connection | None:
        """Permanently retire this thread's connection.

        The connection is removed from the registry FOR GOOD (the next
        ``_conn()`` creates a fresh one), recorded in ``_poisoned`` and
        CLOSED. Closing is the only hard guarantee that even a raw
        reference kept elsewhere cannot quietly keep working: any further
        use of the closed object raises ``sqlite3.ProgrammingError``.

        Closing DISCARDS whatever uncommitted state the connection held —
        including an outer transaction opened by the caller. That is a
        deliberate, documented sacrifice: invalidation happens only when a
        savepoint cleanup failed, i.e. when the connection's state is no
        longer known, and claiming "the caller's transaction survived" at
        that point would be a lie (see AtomicOp). This is NOT the forbidden
        global-``rollback()`` fallback: no rollback is issued on a healthy
        connection, and other threads' connections are never touched.

        ``expected`` (the connection whose cleanup actually failed) is
        compared by identity: on mismatch the registry entry is left
        untouched — a failure on one connection must never retire another.
        Idempotent: invalidating an already-retired connection is a no-op
        (no second physical close, no history damage). Close errors are
        logged with their stage, counted (:meth:`close_failure_count`) and
        never raised (they must not mask the original operation error).

        HONEST CONTRACT — two distinct states, and the diagnostic history
        NEVER holds a failed-close object:

        * State A (close succeeded): the object is out of the registry,
          the wrapper hands out a fresh connection next, and even stale
          raw references fail loudly (``sqlite3.ProgrammingError``). A
          closed object is harmless, so it MAY be kept in the bounded
          ``_poisoned`` window for exact identity diagnosis.
        * State B (physical close FAILED): the object is STILL out of the
          registry for good and the wrapper never returns it again, but a
          reference held OUTSIDE the lifecycle may physically keep
          working — nothing can block it without a proxy layer this
          architecture deliberately does not have. The wrapper keeps ONLY
          metadata (``_retirements``: token, thread, reason, close_ok) and
          releases every object reference as soon as the close attempt is
          over — a potentially open connection with unknown transaction
          state is never retained for diagnostics. The failure is
          diagnosable via :meth:`close_failure_count`, the retirement log
          and the stage-tagged error logs. Production stores keep no raw
          references (they all share the one wrapper), so State B confines
          the risk to hypothetical external holders only.

        SYNCHRONISATION: the physical close runs as an in-flight tracked
        operation (``_inflight`` under the shared lock). A concurrent
        :meth:`close` (shutdown) is the lifecycle barrier: it waits for
        every invalidation started before or during the shutdown to finish
        its physical close before returning.
        """
        tid = threading.get_ident()
        with self._cv:
            if self._closed:
                return None  # shutdown: never resurrect, never re-create
            c = self._conns.get(tid)
            if c is None:
                return None
            if expected is not None and c is not expected:
                return None
            del self._conns[tid]          # out of the lifecycle for good
            self._retire_seq += 1
            token = self._retire_seq
            self._inflight += 1           # close() must wait for us
        log = logging.getLogger("app.core.db")
        log.error("invalidating thread %s connection (retirement #%s): %s",
                  tid, token, reason)
        closed_ok = True
        try:
            c.close()
        except Exception as exc:
            closed_ok = False
            with self._cv:
                self._close_failures += 1
            # NB: pre-formatted %r string, NOT the exception object and
            # NOT exc_info — a retained log record holding either pins the
            # traceback (frames -> every local the close path touched) for
            # as long as ANY handler keeps the record. The record must
            # carry only immutable strings.
            log.error("[stage=invalidation] physical close of retired "
                      "connection #%s FAILED: %r; it is out of the registry "
                      "either way, but a reference held outside the "
                      "lifecycle may still work", token, repr(exc))
        with self._cv:
            if closed_ok:
                # a CLOSED object is harmless: bounded identity diagnosis
                self._poisoned.append(c)
            # metadata-only record in BOTH states — failed-close objects
            # are never retained by the wrapper
            self._retirements.append((token, tid, reason, closed_ok))
            self._inflight -= 1
            self._cv.notify_all()
        return c

    def is_poisoned(self, conn) -> bool:
        """True if ``conn`` was retired via :meth:`invalidate_current` AND
        physically closed (State A) within the bounded diagnostic window
        (the last ``_POISON_HISTORY`` State-A retentions).

        This is a DIAGNOSTIC journal, not the protection mechanism: the
        actual guarantee is the registry removal (plus the physical close
        in State A). State-B objects (failed close) are deliberately NOT
        retained — they are not reported here; their retirement is visible
        in the ``_retirements`` metadata log and ``close_failure_count()``.
        Evicted entries return False by design; a held object's identity
        can never alias a new connection.
        """
        with self._lock:
            return any(p is conn for p in self._poisoned)

    def close_failure_count(self) -> int:
        """How many physical closes failed across the WHOLE wrapper
        lifecycle — invalidations AND shutdowns (single unified counter).
        Diagnostics only; never part of the protection mechanism."""
        with self._lock:
            return self._close_failures

CURRENT_VERSION = 18

_SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    topic_id INTEGER NOT NULL,
    min_seconds INTEGER NOT NULL DEFAULT 30
);
CREATE TABLE IF NOT EXISTS sources (
    channel_id INTEGER PRIMARY KEY,
    -- 3.13.0: nullable — "imported (FR-11 per-account import), not
    -- categorized yet"; assigned sources keep a non-NULL category_id.
    category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
    account_id INTEGER
);
CREATE TABLE IF NOT EXISTS sent (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    PRIMARY KEY(chat_id, msg_id)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archived (
    channel_id INTEGER PRIMARY KEY,
    archived_at INTEGER NOT NULL
);
"""


class Database:
    """Thin, testable repository over a single sqlite connection."""

    def _ensure_column(self, table: str, col: str, coltype: str) -> None:
        """Idempotent ADD COLUMN (SQLite lacks ALTER ... ADD COLUMN IF NOT EXISTS)."""
        names = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
        if col not in names:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coltype}")

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self) -> None:
        conn = self.conn
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN")
        try:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'")
            version = 1
            if cur.fetchone():
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                version = int(row["value"]) if row else 1
            else:
                version = 1

            if version < 2:
                has_channels = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='channels'"
                ).fetchone()
                if has_channels:
                    conn.execute("ALTER TABLE channels RENAME TO sources")
                conn.executescript(_SCHEMA_V2)
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','2') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 3:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS archived ("
                    " channel_id INTEGER PRIMARY KEY,"
                    " archived_at INTEGER NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','3') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 4:
                conn.executescript(schema_v5.EVENTS_SQL)
                conn.executescript(schema_v5.QUEUE_SQL)
                conn.executescript(schema_v5.RULES_SQL)
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','4') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 5:
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','5') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 6:
                # Delivery state machine: operation + delivered message id.
                cols = conn.execute("PRAGMA table_info(queue)").fetchall()
                names = {r[1] for r in cols}
                if "operation_id" not in names:
                    conn.execute("ALTER TABLE queue ADD COLUMN operation_id TEXT")
                if "delivered_msg_id" not in names:
                    conn.execute("ALTER TABLE queue ADD COLUMN delivered_msg_id INTEGER")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','6') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 7:
                # Content-management layer: posts + album items, password
                # access, and multi-account support. All additive; existing
                # rows keep working (account_id/post_id/deleted_at default).
                conn.executescript(schema_v5.POSTS_SQL)
                conn.executescript(schema_v5.ACCESS_SQL)
                conn.executescript(schema_v5.ACCOUNTS_SQL)
                self._ensure_column("queue", "account_id", "INTEGER")
                self._ensure_column("queue", "post_id", "INTEGER")
                self._ensure_column("queue", "deleted_at", "REAL")
                self._ensure_column("sources", "account_id", "INTEGER")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','7') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 8:
                # 3.7.1: real media metadata so the Mini App can show actual
                # thumbnails / file info (not decorative icons), plus explicit
                # multi-account lifecycle columns. All additive; existing rows
                # keep working (new columns default to NULL/0).
                self._ensure_column("post_items", "file_id", "TEXT")
                self._ensure_column("post_items", "file_name", "TEXT")
                self._ensure_column("post_items", "file_size", "INTEGER")
                self._ensure_column("accounts", "is_primary", "INTEGER NOT NULL DEFAULT 0")
                self._ensure_column("accounts", "last_error", "TEXT")
                self._ensure_column("accounts", "last_connected", "REAL")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','8') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 9:
                # 3.7.5: allow-list access control. The owner (OWNER_ID) is
                # implicit; every other user needs an explicit allowed_users row
                # to pass the password gate. Additive (CREATE IF NOT EXISTS); the
                # owner is never represented here and never loses access.
                conn.executescript(schema_v5.ALLOWED_USERS_SQL)
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','9') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 10:
                # 3.10.0 / FR-08: Topics — first-class routing destinations.
                # Additive: a new `topics` table + a `routing_mode` setting that
                # DEFAULTS to "legacy" so existing single-target behaviour is
                # unchanged until the operator opts into "topics". Legacy
                # source/category/global rules are left intact. Reversible by
                # dropping the table + removing the setting (see rollback.md).
                conn.executescript(schema_v5.TOPICS_SQL)
                # Per-destination delivery log for multi-Topic sends (FR-08): a
                # JSON list of "chat:forum" already delivered, so a retry never
                # re-sends to a destination that already got the post.
                self._ensure_column("queue", "delivered_dests", "TEXT")
                # NOTE: no `settings` row is inserted. `get_routing_mode()`
                # defaults to "legacy" when the row is absent, so the migration
                # never touches the settings table (keeps backup/snapshot row
                # comparisons stable) and the mode only materialises once the
                # operator explicitly changes it.
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','10') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 11:
                # 3.10.1 / FR-08: allow_text policy field (plain text / link
                # posts). Additive nullable column on the three rule tables;
                # NULL == "not set" (conservative default False), so existing
                # installations never start routing text until the operator
                # explicitly allows it. Legacy routing is unaffected.
                self._ensure_column("source_settings", "allow_text", "INTEGER")
                self._ensure_column("category_settings", "allow_text", "INTEGER")
                self._ensure_column("topics", "allow_text", "INTEGER")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','11') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 12:
                # 3.12.0 / search: normalized, searchable columns on posts.
                # SQLite's lower()/LIKE case-folding is ASCII-only, so the
                # values are produced in Python (Unicode str.lower +
                # whitespace collapse) and backfilled here. Additive and
                # idempotent; every write path (capture_single / capture_album
                # / set_caption) fills both columns, so after the backfill the
                # index can only be maintained by the application. Rollback:
                # DROP both columns -- the v11 code searched raw captions and
                # ignores them entirely (strict superset, no data loss).
                self._ensure_column("posts", "caption_l", "TEXT")
                self._ensure_column("posts", "file_names_l", "TEXT")
                self._backfill_search_text(conn)
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','12') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 13:
                # 3.13.0: three ADDITIVE objects — a strict superset of v12.
                # The 3.12.0 code ignores every one of them, so a rollback is
                # "deploy 3.12.0 code on the v13 schema" or a backup restore.
                # 1) posts.caption_explicit — the operator edited the caption
                #    explicitly; auto-send must use the post's caption as-is.
                #    Default 0 = legacy rule rendering (byte-for-byte).
                self._ensure_column("posts", "caption_explicit",
                                    "INTEGER NOT NULL DEFAULT 0")
                # caption_original — the capture-time caption, preserved
                # across edits (the editor's "Оригинал" button). Legacy rows
                # are backfilled from the current caption (idempotent; rows
                # that were already edited before 3.13.0 keep their edited
                # text as the best available original).
                self._ensure_column("posts", "caption_original", "TEXT")
                conn.execute(
                    "UPDATE posts SET caption_original=caption "
                    "WHERE caption_original IS NULL AND caption IS NOT NULL")
                # 2) source_accounts — which account captured which source
                #    channel (FR-11: per-account import + media fallback).
                # 3) forwarded — manual-forward ledger (FR-09.3): duplicate
                #    protection + delivery history for manual forwards.
                conn.executescript(schema_v5.FORWARDED_SQL)
                # queue.topic_id — the forum topic (topics.topic_id) a row is
                # delivered to in routing_mode=topics. NULLABLE and purely
                # ADDITIVE: the legacy single-target path writes nothing, and
                # the 3.12.0 code does not see the column at all.
                self._ensure_column("queue", "topic_id", "INTEGER")
                # 4) sources.category_id becomes NULLABLE (SQLite cannot
                #    ALTER COLUMN constraints, so the table is rebuilt — a
                #    non-breaking relaxation: every existing row keeps its
                #    value, only NULL ("imported, not categorized yet") is
                #    now possible. FR-11: a per-account import must be able
                #    to create a source row BEFORE the operator picks its
                #    category; the old NOT NULL forced an assign-first
                #    order the import flow cannot satisfy.
                _src_cols = conn.execute("PRAGMA table_info(sources)").fetchall()
                if any(r[1] == "category_id" and r[3] == 1 for r in _src_cols):
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS sources_v13_new ("
                        " channel_id INTEGER PRIMARY KEY,"
                        " category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,"
                        " account_id INTEGER)")
                    conn.execute(
                        "INSERT INTO sources_v13_new(channel_id, category_id, account_id) "
                        "SELECT channel_id, category_id, account_id FROM sources")
                    conn.execute("DROP TABLE sources")
                    conn.execute("ALTER TABLE sources_v13_new RENAME TO sources")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','13') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 14:
                # product-completion / FR-02: intake-error journal. Messages
                # whose capture or queue-add FAILED were previously lost in
                # the logs; the operator now sees, dismisses and safely
                # re-adds them in the UI. Purely additive (new table, no
                # existing object touched): the v13 code simply never reads
                # `intake_errors`, so rollback = deploy v13 code or restore
                # a backup. CREATE IF NOT EXISTS keeps it idempotent.
                from app.core.intake import INTAKE_ERRORS_SQL
                conn.executescript(INTAKE_ERRORS_SQL)
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','14') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 15:
                # product-completion / FR-07: link-vs-text distinction and
                # document extension/MIME filters. Additive nullable columns
                # on the three rule tables; NULL means "not set":
                #   allow_link NULL -> follows allow_text (legacy behaviour),
                #   file_exts/file_mimes NULL/empty -> filter inactive.
                # Existing configurations keep their exact routing behaviour.
                for _tbl in ("source_settings", "category_settings", "topics"):
                    self._ensure_column(_tbl, "allow_link", "INTEGER")
                    self._ensure_column(_tbl, "file_exts", "TEXT")
                    self._ensure_column(_tbl, "file_mimes", "TEXT")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','15') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 16:
                # data-integrity pass / FR-06: the REAL capture-time media
                # metadata (duration/size/resolution/mime/file_name via
                # rules.media_meta) as JSON, so the route preview and parity
                # checks use the SAME metadata the send path had — not None
                # placeholders. NULL for rows captured before v16 (old posts
                # report honest "unknown" verdicts). Additive nullable column;
                # no existing object touched, idempotent, v13/v15 code simply
                # never reads the column.
                self._ensure_column("posts", "meta_json", "TEXT")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','16') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 17:
                # 3.15.5: the ids of the delivered message(s) PER destination.
                # The topic routing path used to discard send_file()'s return
                # value entirely, so delivered_msg_id stayed NULL and the UI
                # could not offer the «Опубликовано ↗» jump (owner: post #5009).
                # JSON list of message ids (albums deliver one message per
                # element). ADDITIVE — old rows simply have no ids.
                # NOTE: this MUST be its own version step — an ensure inside
                # the old `version < 5` block never runs on databases that
                # are already at v16 (the prod deploy of 3.15.5 caught this).
                self._ensure_column("queue", "delivered_msg_ids", "TEXT")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','17') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            if version < 18:
                # 3.27.19: content-fingerprint dedup registry (owner order:
                # duplicates by COMBINED identifying features). Additive new
                # table only; no existing row/column is touched, so a rollback
                # is simply dropping the table.
                conn.executescript(schema_v5.DEDUP_SQL)
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version','18') "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    # -- 3.12.0 search backfill --------------------------------------------
    def _backfill_search_text(self, conn) -> None:
        """Fill ``posts.caption_l`` / ``posts.file_names_l`` for existing rows.

        Normalization runs in Python (Unicode-aware ``str.lower()``) -- the
        SQLite builtin ``lower()`` is ASCII-only and would keep Cyrillic
        uppercase captions unsearchable. Idempotent: rows that already have
        both values are skipped, so a re-run (or a fresh DB) is a no-op."""
        # Local import: posts.py imports this module (circular at module level).
        from app.core.posts import _file_names_of, norm_search_text
        rows = conn.execute(
            "SELECT id, caption FROM posts "
            "WHERE caption_l IS NULL OR file_names_l IS NULL").fetchall()
        if not rows:
            return
        names: dict[int, list] = {}
        step = 500
        ids = [r["id"] for r in rows]
        for i in range(0, len(ids), step):
            chunk = ids[i:i + step]
            marks = ",".join("?" * len(chunk))
            for it in conn.execute(
                    "SELECT post_id, file_name FROM post_items "
                    f"WHERE post_id IN ({marks})", chunk).fetchall():
                names.setdefault(it["post_id"], []).append(it["file_name"])
        for r in rows:
            conn.execute(
                "UPDATE posts SET caption_l=?, file_names_l=? WHERE id=?",
                (norm_search_text(r["caption"]),
                 _file_names_of([{"file_name": n} for n in names.get(r["id"], [])]),
                 r["id"]))

    # -- generic settings -------------------------------------------------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    def all_settings(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT key, value FROM settings").fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}

    # -- admin audit ------------------------------------------------------
    def audit(self, action: str, *, target: str | None = None,
              user_id: int | None = None, detail: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO admin_audit(ts, action, target, user_id, detail) VALUES(?,?,?,?,?)",
            (time.time(), action, target, user_id, detail),
        )
        self.conn.commit()

    def recent_audit(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # -- topics (3.10.0 / FR-08) ------------------------------------------
    # Additive routing destinations. Deleting/disabling a Topic never touches
    # posts / post_items / sent / queue history.
    _TOPICS_POLICY_BOOL = ("allow_video", "allow_video_note", "allow_animation",
                           "allow_photo", "allow_document", "allow_album", "allow_text",
                           "allow_link")
    _TOPICS_POLICY_INT = ("min_duration", "max_duration", "min_size", "max_size",
                          "min_resolution", "max_resolution")

    def _topic_policy_all(self, policy: dict) -> list:
        """Ordered values for ALL policy columns (absent -> None = inherit)."""
        vals = []
        for k in _topics.POLICY_FIELDS:
            v = (policy or {}).get(k)
            if v is None:
                vals.append(None)
            elif k in self._TOPICS_POLICY_BOOL:
                vals.append(1 if v else 0)
            elif k in self._TOPICS_POLICY_INT:
                vals.append(int(v))
            else:
                vals.append(v)
        return vals

    def list_topics(self) -> list:
        rows = self.conn.execute(
            "SELECT * FROM topics ORDER BY priority DESC, id").fetchall()
        return [_topics.topic_from_row(r) for r in rows]

    def get_topic(self, topic_id: int):
        row = self.conn.execute("SELECT * FROM topics WHERE id=?", (topic_id,)).fetchone()
        return _topics.topic_from_row(row) if row else None

    def get_routing_mode(self) -> str:
        m = self.get_setting("routing_mode", _topics.ROUTING_LEGACY)
        return m if m in _topics.VALID_ROUTING else _topics.ROUTING_LEGACY

    def set_routing_mode(self, mode: str) -> None:
        if mode not in _topics.VALID_ROUTING:
            raise ValueError(f"invalid routing_mode: {mode!r}")
        self.set_setting("routing_mode", mode)

    def insert_topic(self, *, name: str, enabled: bool = True,
                     chat_id: int | None = None, forum_topic_id: int | None = None,
                     priority: int = 0, source_ids: list | None = None,
                     category_ids: list | None = None,
                     policy: dict | None = None) -> int:
        now = time.time()
        cols = ["name", "enabled", "chat_id", "topic_id", "priority",
                "source_ids", "category_ids"] + list(_topics.POLICY_FIELDS)
        vals = [str(name).strip(), 1 if enabled else 0, chat_id, forum_topic_id,
                int(priority or 0), json.dumps(source_ids or []),
                json.dumps(category_ids or [])] + self._topic_policy_all(policy)
        upd = ",".join(f"{c}=excluded.{c}" for c in cols if c != "name")
        ph = ",".join("?" * len(vals))
        cur = self.conn.execute(
            "INSERT INTO topics(" + ",".join(cols) + ",created_at,updated_at) "
            "VALUES(" + ph + ",?,?) ON CONFLICT(name) DO UPDATE SET "
            + upd + ",updated_at=excluded.updated_at", vals + [now, now])
        self.conn.commit()
        return int(cur.lastrowid)

    def update_topic(self, topic_id: int, *, name=_UNSET, enabled=_UNSET,
                     chat_id=_UNSET, forum_topic_id=_UNSET, priority=_UNSET,
                     source_ids=_UNSET, category_ids=_UNSET,
                     policy: dict | None = None) -> bool:
        sets, params = [], []

        def _add(col, val):
            sets.append(col + "=?")
            params.append(val)

        if name is not _UNSET:
            _add("name", str(name).strip())
        if enabled is not _UNSET:
            _add("enabled", 1 if enabled else 0)
        if chat_id is not _UNSET:
            _add("chat_id", chat_id)
        if forum_topic_id is not _UNSET:
            _add("topic_id", forum_topic_id)
        if priority is not _UNSET:
            _add("priority", int(priority or 0))
        if source_ids is not _UNSET:
            _add("source_ids", json.dumps(source_ids or []))
        if category_ids is not _UNSET:
            _add("category_ids", json.dumps(category_ids or []))
        if policy is not None:
            for k in _topics.POLICY_FIELDS:
                if k in policy:
                    v = policy[k]
                    if v is None:
                        _add(k, None)
                    elif k in self._TOPICS_POLICY_BOOL:
                        _add(k, 1 if v else 0)
                    elif k in self._TOPICS_POLICY_INT:
                        _add(k, int(v))
                    else:
                        _add(k, v)
        if not sets:
            return False
        sets.append("updated_at=?")
        params.append(time.time())
        params.append(topic_id)
        self.conn.execute("UPDATE topics SET " + ",".join(sets) + " WHERE id=?", params)
        self.conn.commit()
        return True

    def delete_topic(self, topic_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM topics WHERE id=?", (topic_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # -- categories -------------------------------------------------------
    def list_categories(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT c.id, c.name, c.topic_id, c.min_seconds, "
            "(SELECT COUNT(*) FROM sources s WHERE s.category_id=c.id) AS source_count "
            "FROM categories c ORDER BY c.id"
        ).fetchall()
        return [dict(r) for r in rows]

    def default_category(self, name: str = "Global") -> int | None:
        """3.27.12: id of the fallback category for UNCATEGORIZED sources.

        Prod finding (02.01): every video of a source with category_id
        NULL was dead-lettered "no destination topic" — 134 missing
        posts. The delivery path routes such sources to this general
        bucket instead. Returns None when no category with that name
        exists (then the historical dead-letter behaviour stands)."""
        try:
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key='rule.default_category'"
            ).fetchone()
        except Exception:
            row = None
        name = (row[0] if row else "") or name
        try:
            cat = self.conn.execute(
                "SELECT id FROM categories WHERE name=? LIMIT 1",
                (name,)).fetchone()
            return int(cat[0]) if cat else None
        except Exception:
            return None

    def get_category(self, category_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT c.id, c.name, c.topic_id, c.min_seconds, "
            "(SELECT COUNT(*) FROM sources s WHERE s.category_id=c.id) AS source_count "
            "FROM categories c WHERE c.id=?", (category_id,)
        ).fetchone()
        return dict(row) if row else None

    def create_category(self, name, topic_id, min_seconds) -> int:
        cur = self.conn.execute(
            "INSERT INTO categories(name,topic_id,min_seconds) VALUES(?,?,?)",
            (name, topic_id, min_seconds),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_category(self, category_id, name, topic_id, min_seconds) -> int:
        cur = self.conn.execute(
            "UPDATE categories SET name=?, topic_id=?, min_seconds=? WHERE id=?",
            (name, topic_id, min_seconds, category_id),
        )
        self.conn.commit()
        return cur.rowcount

    def delete_category(self, category_id: int) -> int:
        self.conn.execute("DELETE FROM sources WHERE category_id=?", (category_id,))
        self.conn.execute("DELETE FROM category_settings WHERE category_id=?", (category_id,))
        cur = self.conn.execute("DELETE FROM categories WHERE id=?", (category_id,))
        self.conn.commit()
        return cur.rowcount

    # -- assignments ------------------------------------------------------
    def _category_exists(self, category_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM categories WHERE id=?", (category_id,)
        ).fetchone() is not None

    def assignment_for(self, channel_id: int) -> int | None:
        row = self.conn.execute(
            "SELECT category_id FROM sources WHERE channel_id=?", (channel_id,)
        ).fetchone()
        # category_id is NULLABLE (imported, not categorized yet — same
        # contract all_assignments() enforces). An uncategorized source is
        # simply UNASSIGNED: never int(None) -> TypeError (the production
        # crash that silently dropped every message of such sources).
        if not row or row["category_id"] is None:
            return None
        return int(row["category_id"])

    def all_assignments(self) -> dict[int, int]:
        # 3.13.0: category_id is nullable (imported, not categorized yet) —
        # unassigned sources are simply absent from the assignment map.
        rows = self.conn.execute("SELECT channel_id, category_id FROM sources").fetchall()
        return {int(r["channel_id"]): int(r["category_id"]) for r in rows
                if r["category_id"] is not None}

    def all_sources(self) -> dict[int, dict]:
        """Every configured source with its category + owning account.

        Returns ``{channel_id: {"category_id": int|None, "account_id": int|None}}``.
        Used so the unified catalog shows ALL configured sources (across every
        account) even ones the primary client cannot currently see — no source
        is ever silently hidden just because it left the primary's dialog list.
        """
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(sources)")}
        has_acc = "account_id" in cols
        rows = self.conn.execute("SELECT channel_id, category_id" +
                                 (", account_id" if has_acc else "") +
                                 " FROM sources").fetchall()
        out: dict[int, dict] = {}
        for r in rows:
            out[int(r["channel_id"])] = {
                "category_id": int(r["category_id"]) if r["category_id"] is not None else None,
                "account_id": (int(r["account_id"]) if has_acc and r["account_id"] is not None else None),
            }
        return out

    def set_assignment(self, channel_id: int, category_id: int) -> None:
        if not self._category_exists(category_id):
            raise ValueError("category does not exist")
        self.conn.execute(
            "INSERT INTO sources(channel_id,category_id) VALUES(?,?) "
            "ON CONFLICT(channel_id) DO UPDATE SET category_id=excluded.category_id",
            (channel_id, category_id),
        )
        self.conn.commit()

    def unassign(self, channel_id: int) -> None:
        self.conn.execute("DELETE FROM sources WHERE channel_id=?", (channel_id,))
        self.conn.commit()

    def bulk_assign(self, channel_ids, category_id) -> None:
        if not self._category_exists(category_id):
            raise ValueError("category does not exist")
        for channel_id in channel_ids:
            self.conn.execute(
                "INSERT INTO sources(channel_id,category_id) VALUES(?,?) "
                "ON CONFLICT(channel_id) DO UPDATE SET category_id=excluded.category_id",
                (channel_id, category_id),
            )
        self.conn.commit()

    def import_sources(self, channel_ids, *, account_id: int) -> dict:
        """3.13.0 T5.1 (FR-11): per-account source import.

        The unified catalog has ONE row per channel: a channel the catalog
        already knows keeps its row (the first importer wins — no duplicates
        through several accounts). A new channel gets a row owned by THIS
        account (account_id). Every imported channel is also recorded in
        source_accounts (channel, account) — the media resolver uses that
        table as its candidate order, so a channel seen by several accounts
        can be re-resolved through any of them.

        Returns {"added": n_new, "existing": n_known}.
        """
        ids = [int(c) for c in channel_ids]
        existing = {int(r["channel_id"]) for r in
                    self.conn.execute("SELECT channel_id FROM sources")}
        added = 0
        now = time.time()
        for cid in ids:
            if cid not in existing:
                cur = self.conn.execute(
                    "INSERT INTO sources(channel_id, category_id, account_id) "
                    "VALUES(?, NULL, ?) ON CONFLICT(channel_id) DO NOTHING",
                    (cid, int(account_id)))
                if cur.rowcount:
                    added += 1
            self.conn.execute(
                "INSERT OR IGNORE INTO source_accounts(channel_id, account_id, first_seen) "
                "VALUES (?,?,?)", (cid, int(account_id), now))
        self.conn.commit()
        return {"added": added, "existing": len(ids) - added}

    def accounts_for_channel(self, channel_id: int) -> list[int]:
        """FR-11 (product-completion): which reading accounts have SEEN this
        channel (the source_accounts map). The unified catalog shows this so
        the operator knows who can resolve the source's media, not just who
        is currently ASSIGNED."""
        rows = self.conn.execute(
            "SELECT account_id FROM source_accounts WHERE channel_id=? "
            "ORDER BY account_id", (int(channel_id),)).fetchall()
        return [int(r[0]) for r in rows]

    def bulk_unassign(self, channel_ids) -> None:
        if not channel_ids:
            return
        q = ",".join("?" * len(channel_ids))
        self.conn.execute(f"DELETE FROM sources WHERE channel_id IN ({q})", channel_ids)
        self.conn.commit()

    # -- archive -----------------------------------------------------------
    def is_archived(self, channel_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM archived WHERE channel_id=?", (channel_id,)
        ).fetchone() is not None

    def archived_set(self) -> set[int]:
        rows = self.conn.execute("SELECT channel_id FROM archived").fetchall()
        return {int(r["channel_id"]) for r in rows}

    def archive(self, channel_id: int) -> None:
        self.conn.execute(
            "INSERT INTO archived(channel_id, archived_at) VALUES(?,?) "
            "ON CONFLICT(channel_id) DO UPDATE SET archived_at=excluded.archived_at",
            (channel_id, int(time.time())),
        )
        self.conn.commit()

    def restore(self, channel_id: int) -> None:
        self.conn.execute("DELETE FROM archived WHERE channel_id=?", (channel_id,))
        self.conn.commit()

    def bulk_archive(self, channel_ids) -> None:
        if not channel_ids:
            return
        now = int(time.time())
        for cid in channel_ids:
            self.conn.execute(
                "INSERT INTO archived(channel_id, archived_at) VALUES(?,?) "
                "ON CONFLICT(channel_id) DO UPDATE SET archived_at=excluded.archived_at",
                (cid, now),
            )
        self.conn.commit()

    def bulk_restore(self, channel_ids) -> None:
        if not channel_ids:
            return
        q = ",".join("?" * len(channel_ids))
        self.conn.execute(f"DELETE FROM archived WHERE channel_id IN ({q})", channel_ids)
        self.conn.commit()

    # -- dedup ------------------------------------------------------------

    def is_sent(self, chat_id: int, msg_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM sent WHERE chat_id=? AND msg_id=?", (chat_id, msg_id)
        ).fetchone() is not None

    def mark_sent(self, chat_id: int, msg_id: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO sent(chat_id,msg_id) VALUES(?,?)", (chat_id, msg_id)
        )
        self.conn.commit()

    # -- 3.27.19 content-fingerprint dedup ---------------------------------

    def content_dup(self, fp) -> dict | None:
        """Return the registry row proving this fingerprint was delivered
        before, or None. Only COMPLETE keys can match (see dedup.py)."""
        keys = fp.keys()
        if not keys:
            return None
        q = " OR ".join("fp=?" for _ in keys)
        row = self.conn.execute(
            f"SELECT fp, first_dm, first_source, first_ts FROM "
            f"media_fingerprints WHERE {q}", keys).fetchone()
        return dict(row) if row is not None else None

    def content_register(self, fp, delivered_msg_id=None, source_id=None) -> None:
        """Record every complete key of ``fp`` (INSERT OR IGNORE — the first
        delivery of a file wins; later hits only bump ``hits``)."""
        import time as _time
        keys = fp.keys()
        if not keys:
            return
        now = _time.time()
        for k in keys:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO media_fingerprints"
                "(fp, doc_id, size, duration, file_name, mime,"
                " first_dm, first_source, first_ts)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (k, fp.doc_id, fp.size, fp.duration, fp.file_name, fp.mime,
                 delivered_msg_id, source_id, now))
            if cur.rowcount == 0:
                # an alternative key for an already-registered file
                self.conn.execute(
                    "UPDATE media_fingerprints SET hits=hits+1 WHERE fp=?",
                    (k,))
        self.conn.commit()

    def dedup_forget(self, msg_ids) -> None:
        """3.27.21 — drop fingerprints registered against the given delivered
        message ids (used when a delivered pair is rebuilt, so the re-send
        is not filtered by the 3.27.19 content-dedup registry)."""
        for mid in msg_ids or []:
            try:
                self.conn.execute(
                    "DELETE FROM media_fingerprints WHERE first_dm=?",
                    (int(mid),))
            except (TypeError, ValueError):
                continue
        self.conn.commit()

    def rebuild_reset(self, task_id: int, source_id: int,
                      tg_msg_id: int) -> None:
        """3.27.21 — send an already-succeeded queue row back through the
        normal pipeline (rebuild of self-made «frame + video» pairs).
        Clears the delivery bookkeeping AND the ``sent`` source guard, so
        the re-delivery actually sends instead of short-circuiting."""
        self.conn.execute(
            "DELETE FROM sent WHERE chat_id=? AND msg_id=?",
            (int(source_id), int(tg_msg_id)))
        self.conn.execute(
            "UPDATE queue SET status='pending', started_at=NULL,"
            " completed_at=NULL, lease_until=NULL, lease_owner=NULL,"
            " next_attempt_at=NULL, last_error=NULL, delivered_msg_id=NULL,"
            " delivered_msg_ids=NULL, delivered_dests=NULL WHERE id=?",
            (int(task_id),))
        self.conn.commit()

    # -- 3.13.0 manual-forward ledger (FR-09.3) ----------------------------
    # `dest_topic` uses 0 as the "no forum topic" sentinel (Telegram's root
    # topic), so the UNIQUE key can never be defeated by NULL semantics.
    def forwarded_exists(self, dest_chat: int, dest_topic: int | None,
                         source_id: int, origin_msg_id: int,
                         mode: str) -> dict | None:
        row = self.conn.execute(
            """SELECT id, delivered_msg_id, ts FROM forwarded
               WHERE dest_chat=? AND dest_topic=? AND source_id=?
                 AND origin_msg_id=? AND mode=?""",
            (dest_chat, dest_topic or 0, source_id, origin_msg_id, mode),
        ).fetchone()
        return dict(row) if row is not None else None

    def record_forwarded(self, dest_chat: int, dest_topic: int | None,
                         source_id: int, origin_msg_id: int, mode: str,
                         delivered_msg_id: int | None = None) -> bool:
        """Record a SUCCESSFUL manual forward (idempotent: an explicit
        re-send with allow_duplicate updates the existing row)."""
        self.conn.execute(
            """INSERT INTO forwarded
                   (dest_chat, dest_topic, source_id, origin_msg_id, mode,
                    delivered_msg_id, ts)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(dest_chat, dest_topic, source_id, origin_msg_id, mode)
               DO UPDATE SET delivered_msg_id = COALESCE(
                                 excluded.delivered_msg_id,
                                 forwarded.delivered_msg_id),
                             ts = excluded.ts""",
            (dest_chat, dest_topic or 0, source_id, origin_msg_id, mode,
             delivered_msg_id, time.time()),
        )
        self.conn.commit()
        return True

    def list_forwarded(self, source_id: int, origin_msg_id: int) -> list:
        """Delivery history of a post's manual forwards (newest last)."""
        rows = self.conn.execute(
            """SELECT dest_chat, dest_topic, mode, delivered_msg_id, ts
               FROM forwarded
               WHERE source_id=? AND origin_msg_id=? ORDER BY ts, id""",
            (source_id, origin_msg_id),
        ).fetchall()
        return [dict(r) for r in rows]
