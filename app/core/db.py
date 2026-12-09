"""SQLite persistence for tg-video (runtime DB stays on the mini PC only).

Versioned, transactional, idempotent migrations preserve v1 data
(channels -> sources) and the dedup table.
"""
from __future__ import annotations

import sqlite3
import threading
import time

from app.core import schema_v5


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

    _INTERNAL = ("_path", "_timeout", "_row_factory", "_lock", "_conns", "_closed")

    def __init__(self, path, *, timeout: float = 30.0,
                 row_factory=sqlite3.Row) -> None:
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_timeout", timeout)
        object.__setattr__(self, "_row_factory", row_factory)
        object.__setattr__(self, "_lock", threading.Lock())
        object.__setattr__(self, "_conns", {})
        object.__setattr__(self, "_closed", False)

    def _conn(self) -> sqlite3.Connection:
        tid = threading.get_ident()
        with self._lock:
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
        with self._lock:
            self._closed = True
            for c in self._conns.values():
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._conns.clear()

CURRENT_VERSION = 9

_SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    topic_id INTEGER NOT NULL,
    min_seconds INTEGER NOT NULL DEFAULT 30
);
CREATE TABLE IF NOT EXISTS sources (
    channel_id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE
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
            conn.commit()
        except Exception:
            conn.rollback()
            raise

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

    # -- categories -------------------------------------------------------
    def list_categories(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT c.id, c.name, c.topic_id, c.min_seconds, "
            "(SELECT COUNT(*) FROM sources s WHERE s.category_id=c.id) AS source_count "
            "FROM categories c ORDER BY c.id"
        ).fetchall()
        return [dict(r) for r in rows]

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
        return int(row["category_id"]) if row else None

    def all_assignments(self) -> dict[int, int]:
        rows = self.conn.execute("SELECT channel_id, category_id FROM sources").fetchall()
        return {int(r["channel_id"]): int(r["category_id"]) for r in rows}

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
